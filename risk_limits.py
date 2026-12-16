"""Persistent daily loss limit (UTC day). Pure logic plus a small JSON state file."""
import json
import os
import tempfile
import threading
from datetime import datetime, timezone


class DailyLossTracker:
    def __init__(self, path, limit, clock=None, store=None):
        self.path, self.limit = path, float(limit or 0)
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
            except (TypeError, ValueError):
                self.load_error = "daily P/L state is corrupt"

    def _save_remote(self):
        if self.store is None:
            return
        try:
            self.store.save({"day": self.day, "net": round(self.net, 2)})
        except Exception as exc:
            import logging
            logging.error("Could not save daily P/L state remotely: %s", exc)

    def _save(self):
        try:
            directory = os.path.dirname(self.path) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"day": self.day, "net": round(self.net, 2)}, handle)
            os.replace(tmp, self.path)
        except OSError:
            pass
        self._save_remote()

    def _roll(self):
        today = self._today()
        if today != self.day:
            self.day, self.net = today, 0.0

    def record(self, net_profit):
        """Add a broker-confirmed result."""
        with self.lock:
            self._roll()
            self.net = round(self.net + float(net_profit), 2)
            self._save()

    def record_assumed_loss(self, stake):
        """An order whose result is unknown counts as a full loss (conservative)."""
        self.record(-abs(float(stake)))

    def net_today(self):
        with self.lock:
            self._roll()
            return self.net

    def blocked(self, stake_at_risk=0.0):
        """True when today's net loss, including stakes still open, reaches the limit."""
        with self.lock:
            self._roll()
            if self.limit > 0 and self.load_error:
                return True  # cannot trust today's total: no new orders
            return self.limit > 0 and (self.net - float(stake_at_risk)) <= -self.limit
