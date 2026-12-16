"""Persistent daily loss limit (UTC day). Pure logic plus a small JSON state file."""
import json
import os
import tempfile
import threading
from datetime import datetime, timezone


class DailyLossTracker:
    def __init__(self, path, limit, clock=None):
        self.path, self.limit = path, float(limit or 0)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = threading.RLock()
        self.day, self.net = self._today(), 0.0
        self._load()

    def _today(self):
        return self.clock().strftime("%Y-%m-%d")

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            if data.get("day") == self._today():
                self.net = float(data.get("net", 0.0))
        except (OSError, ValueError, TypeError):
            pass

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

    def blocked(self, stake_at_risk=0.0):
        """True when today's net loss, including stakes still open, reaches the limit."""
        with self.lock:
            self._roll()
            return self.limit > 0 and (self.net - float(stake_at_risk)) <= -self.limit
