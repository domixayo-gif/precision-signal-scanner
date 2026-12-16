"""Persistent daily risk limits (UTC day): loss limit, profit target and trade cap.

Pure logic plus a small JSON state file (mirrored to the bot-state branch so a GitHub Actions restart cannot reset it).
Rules that matter:
  * the loss stop and the profit stop are LATCHED for the UTC day: once hit they stay hit, even if a late result
    moves the net back, and a restart cannot clear them;
  * the trade counter is incremented (and persisted) BEFORE an order is sent, so a crash cannot lose a trade;
  * if shared state cannot be read, or an increment cannot be saved, the tracker fails CLOSED (no new orders).
"""
import json
import os
import tempfile
import threading
from datetime import datetime, timezone


class DailyLossTracker:
    def __init__(self, path, limit, clock=None, store=None, profit_target=0.0, max_trades=0):
        self.path, self.limit = path, float(limit or 0)
        self.profit_target, self.max_trades = float(profit_target or 0), int(max_trades or 0)
        self.trades, self.latched, self.save_error = 0, "", ""
        self.store, self.load_error, self._have_local = store, "", False
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = threading.RLock()
        self.day, self.net = self._today(), 0.0
        self._load()
        self._load_remote()

    def _today(self):
        return self.clock().strftime("%Y-%m-%d")

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            if data.get("day") == self._today():
                self.net = float(data.get("net", 0.0))
                self.trades = int(data.get("trades", 0))
                self.latched = str(data.get("latched", "") or "")
                self._have_local = True
        except (OSError, ValueError, TypeError):
            pass

    def _load_remote(self):
        """Shared state (survives runner restarts). If it cannot be read, FAIL CLOSED."""
        if self.store is None:
            return
        try:
            data = self.store.load()
        except Exception as exc:  # network/auth error: do not guess
            self.load_error = f"daily P/L state could not be read: {exc}"
            return
        if isinstance(data, dict) and data.get("day") == self._today():
            try:
                remote = float(data.get("net", 0.0))
                self.net = min(self.net, remote) if self._have_local else remote  # the worse of the two
                self.trades = max(self.trades, int(data.get("trades", 0)))       # the higher count
                self.latched = self.latched or str(data.get("latched", "") or "")
            except (TypeError, ValueError):
                self.load_error = "daily P/L state is corrupt"

    def _retry_remote_load(self, min_interval=30.0):
        """A temporary network error at start-up must not block trading for the rest of the day: retry, still failing closed meanwhile."""
        import time
        now = time.monotonic()
        if now - getattr(self, "_last_retry", -1e9) < min_interval:
            return
        self._last_retry = now
        self.load_error = ""
        self._load_remote()
        if not self.load_error:
            self._latch()
            self._save_local_only()

    def _save_remote(self):
        if self.store is None:
            return
        try:
            self.store.save(self._payload())
            self.save_error = ""
        except Exception as exc:
            import logging
            self.save_error = str(exc)[:160]
            logging.error("Could not save daily risk state remotely: %s", exc)

    def _payload(self):
        return {"day": self.day, "net": round(self.net, 2), "trades": self.trades, "latched": self.latched}

    def _save(self):
        try:
            directory = os.path.dirname(self.path) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._payload(), handle)
            os.replace(tmp, self.path)
        except OSError:
            pass
        self._save_remote()

    def _roll(self):
        today = self._today()
        if today != self.day:
            self.day, self.net, self.trades, self.latched = today, 0.0, 0, ""

    def _latch(self):
        """Latch the day's financial stop the moment a limit is crossed."""
        if self.latched:
            return
        if self.limit > 0 and self.net <= -self.limit:
            self.latched = "daily_loss_limit"
        elif self.profit_target > 0 and self.net >= self.profit_target:
            self.latched = "daily_profit_target"

    def record(self, net_profit):
        """Add a broker-confirmed result."""
        with self.lock:
            self._roll()
            self.net = round(self.net + float(net_profit), 2)
            self._latch()
            self._save()

    def reserve_trade(self):
        """Count one order BEFORE it is sent and persist the count. Returns False (no order) if a limit or a save problem forbids it."""
        with self.lock:
            self._roll()
            if self.stop_reason():
                return False
            self.trades += 1
            self._save()
            if self.store is not None and self.save_error:
                self.trades -= 1          # cannot prove the count survives a restart: fail closed
                self._save_local_only()
                return False
            return True

    def release_trade(self):
        """Give back a reservation when the broker definitely did not create an order."""
        with self.lock:
            self._roll()
            if self.trades > 0:
                self.trades -= 1
                self._save()

    def _save_local_only(self):
        try:
            directory = os.path.dirname(self.path) or "."
            fd, tmp = tempfile.mkstemp(dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._payload(), handle)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def stop_reason(self, stake_at_risk=0.0):
        """Why no new order may be placed today ('' = trading allowed)."""
        with self.lock:
            self._roll()
            self._latch()
            if self.load_error and (self.limit > 0 or self.profit_target > 0 or self.max_trades > 0):
                self._retry_remote_load()
                if self.load_error:
                    return "daily state unreadable"
            if self.latched:
                return self.latched
            if self.limit > 0 and (self.net - float(stake_at_risk)) <= -self.limit:
                return "daily_loss_limit"
            if self.max_trades > 0 and self.trades >= self.max_trades:
                return "max_trades_per_day"
            return ""

    def profit_target_hit(self):
        with self.lock:
            self._roll()
            self._latch()
            return self.latched == "daily_profit_target"

    def record_assumed_loss(self, stake):
        """An order whose result is unknown counts as a full loss (conservative)."""
        self.record(-abs(float(stake)))

    def net_today(self):
        with self.lock:
            self._roll()
            return self.net

    def blocked(self, stake_at_risk=0.0):
        """True when any daily limit forbids a new order (loss incl. open stakes, profit target, trade cap, unreadable state)."""
        return bool(self.stop_reason(stake_at_risk))
