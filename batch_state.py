"""Persistent per-batch risk controls for the PRACTICE scanner.

A batch is one continuous AUTO run. Limits reset only when a completed batch is
explicitly rolled into the next batch; calendar-day changes never reset risk.
"""
import json
import os
import tempfile
import threading
from datetime import datetime, timezone


class BatchState:
    def __init__(self, path, loss_limit=20.0, profit_target=30.0, trade_cap=100,
                 store=None, clock=None):
        self.path = path
        self.loss_limit = float(loss_limit)
        self.profit_target = float(profit_target)
        self.trade_cap = int(trade_cap)
        self.store = store
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = threading.RLock()
        self.batch_number = 0
        self.net = 0.0
        self.accepted = 0
        self.active = False
        self.started_at = None
        self.history = []
        self.load_error = ""
        self.persistence_error = ""
        self._load_local()
        self._load_remote()

    def _snapshot(self):
        return {
            "batch_number": self.batch_number,
            "net": round(self.net, 2),
            "accepted": self.accepted,
            "active": self.active,
            "started_at": self.started_at,
            "history": self.history[-100:],
            "updated_at": self.clock().isoformat(),
        }

    def _apply(self, data):
        if not isinstance(data, dict):
            return
        self.batch_number = max(0, int(data.get("batch_number", 0)))
        self.net = round(float(data.get("net", 0.0)), 2)
        self.accepted = max(0, int(data.get("accepted", 0)))
        self.active = bool(data.get("active", False))
        self.started_at = data.get("started_at")
        history = data.get("history", [])
        self.history = history[-100:] if isinstance(history, list) else []

    def _load_local(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                self._apply(json.load(handle))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError) as exc:
            self.load_error = f"local batch state could not be read: {exc}"

    def _load_remote(self):
        if self.store is None:
            return
        try:
            data = self.store.load()
            if isinstance(data, dict):
                # The remote bot-state branch is the durable source of truth.
                self._apply(data)
        except Exception as exc:
            self.load_error = f"remote batch state could not be read: {exc}"

    def _save(self):
        data = self._snapshot()
        try:
            directory = os.path.dirname(self.path) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, separators=(",", ":"))
                handle.write("\n")
            os.replace(tmp, self.path)
        except OSError as exc:
            self.persistence_error = f"local batch state could not be saved: {exc}"
            return False
        if self.store is not None:
            try:
                if self.store.save(data) is False:
                    raise RuntimeError("remote state store rejected the save")
            except Exception as exc:
                self.persistence_error = f"remote batch state could not be saved: {exc}"
                return False
        self.persistence_error = ""
        return True

    def start_batch(self):
        """Continue an active batch after a process restart, else start the next batch."""
        with self.lock:
            if self.load_error or self.persistence_error:
                return False
            if not self.active:
                self.batch_number += 1
                self.net = 0.0
                self.accepted = 0
                self.started_at = self.clock().isoformat()
                self.active = True
            return self._save()

    def record_accepted(self):
        with self.lock:
            self.accepted += 1
            return self._save()

    def record_result(self, net_profit):
        with self.lock:
            self.net = round(self.net + float(net_profit), 2)
            return self._save()

    def record_assumed_loss(self, stake):
        return self.record_result(-abs(float(stake)))

    def blocked(self, stake_at_risk=0.0):
        with self.lock:
            if self.load_error or self.persistence_error:
                return True
            return self.loss_limit > 0 and (self.net - float(stake_at_risk)) <= -self.loss_limit

    def target_reached(self):
        with self.lock:
            return self.profit_target > 0 and self.net >= self.profit_target

    def cap_reached(self):
        with self.lock:
            return self.trade_cap > 0 and self.accepted >= self.trade_cap

    def finish(self, reason):
        with self.lock:
            if not self.active:
                return False
            self.history.append({
                "batch_number": self.batch_number,
                "net": round(self.net, 2),
                "accepted": self.accepted,
                "reason": str(reason or "AUTO stopped")[:180],
                "started_at": self.started_at,
                "ended_at": self.clock().isoformat(),
            })
            self.history = self.history[-100:]
            self.active = False
            return self._save()

    def status(self):
        with self.lock:
            return {
                "batch_number": self.batch_number,
                "batch_net": round(self.net, 2),
                "batch_trades": self.accepted,
                "batch_active": self.active,
                "batch_loss_limit": self.loss_limit,
                "batch_profit_target": self.profit_target,
                "batch_trade_cap": self.trade_cap,
                "batch_history": self.history[-10:],
                "batch_state_error": self.load_error or self.persistence_error,
            }
