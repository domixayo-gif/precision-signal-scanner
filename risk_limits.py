"""Persistent UTC daily loss accounting with deduplicated broker-order events."""
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone

REMOTE_SAVE_ATTEMPTS = 3


class DailyLossTracker:
    def __init__(self, path, limit, clock=None, store=None):
        self.path, self.limit = path, float(limit or 0)
        self.store, self.load_error, self._have_local = store, "", False
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = threading.RLock()
        self.day = self._today()
        self.base_net = 0.0
        self.events = {}
        self.net = 0.0
        self._load()
        self._refresh_remote()

    def _today(self):
        return self.clock().strftime("%Y-%m-%d")

    @staticmethod
    def _parse_state(data, day):
        if not isinstance(data, dict) or data.get("day") != day:
            return 0.0, {}
        events = {}
        for item in data.get("events", []) or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            try:
                events[str(item["id"])] = float(item["net"])
            except (KeyError, TypeError, ValueError):
                raise ValueError("daily P/L event ledger is corrupt")
        try:
            base = float(data.get("base_net", data.get("net", 0.0)))
        except (TypeError, ValueError):
            raise ValueError("daily P/L base value is corrupt")
        return base, events

    @staticmethod
    def _merge_events(left, right):
        merged = dict(left)
        for event_id, value in right.items():
            # A conflicting duplicate is resolved to the worse value, never the more profitable one.
            merged[event_id] = min(float(merged[event_id]), float(value)) if event_id in merged else float(value)
        return merged

    def _recompute(self):
        self.net = round(self.base_net + sum(self.events.values()), 2)

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            if data.get("day") == self.day:
                self.base_net, self.events = self._parse_state(data, self.day)
                self._recompute()
                self._have_local = True
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError):
            self.load_error = "local daily P/L state is unreadable"

    def _refresh_remote(self):
        """Merge shared order events before risk decisions; unreadable shared state fails closed."""
        if self.store is None:
            return True
        try:
            loader = getattr(self.store, "load_with_version", None)
            data, _version = loader() if callable(loader) else (self.store.load(), None)
            if isinstance(data, dict) and data.get("day") == self.day:
                remote_base, remote_events = self._parse_state(data, self.day)
                self.base_net = min(self.base_net, remote_base) if self._have_local else remote_base
                self.events = self._merge_events(self.events, remote_events)
                self._recompute()
                self._have_local = True
            self.load_error = ""
            return True
        except Exception as exc:
            self.load_error = f"daily P/L state could not be read: {exc}"
            return False

    def _payload(self):
        return {
            "schema": 2,
            "day": self.day,
            "base_net": round(self.base_net, 2),
            "events": [{"id": key, "net": round(value, 2)} for key, value in sorted(self.events.items())],
            "net": round(self.net, 2),
        }

    def _save_local(self):
        try:
            directory = os.path.dirname(self.path) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._payload(), handle, separators=(",", ":"))
            os.replace(tmp, self.path)
            self._have_local = True
        except OSError:
            pass

    def _save_remote(self):
        if self.store is None:
            return True
        loader = getattr(self.store, "load_with_version", None)
        for _ in range(REMOTE_SAVE_ATTEMPTS):
            try:
                remote, version = loader() if callable(loader) else (self.store.load(), None)
                base, events = self.base_net, dict(self.events)
                if isinstance(remote, dict) and remote.get("day") == self.day:
                    remote_base, remote_events = self._parse_state(remote, self.day)
                    base = min(base, remote_base)
                    events = self._merge_events(events, remote_events)
                total = round(base + sum(events.values()), 2)
                payload = {
                    "schema": 2, "day": self.day, "base_net": round(base, 2),
                    "events": [{"id": key, "net": round(value, 2)} for key, value in sorted(events.items())],
                    "net": total,
                }
                if callable(loader):
                    self.store.save(payload, expected_sha=version)
                else:
                    self.store.save(payload)
                self.base_net, self.events, self.net = base, events, total
                self.load_error = ""
                self._save_local()
                return True
            except Exception as exc:
                # A same-file SHA conflict means another writer committed after our read.
                # Re-read and merge the other writer's order events before retrying.
                if type(exc).__name__ == "StateVersionConflict":
                    continue
                self.load_error = f"daily P/L state could not be saved: {exc}"
                import logging
                logging.error("Could not save daily P/L state remotely: %s", exc)
                return False
        self.load_error = "daily P/L state kept changing during compare-and-swap retries"
        return False

    def _save(self):
        self._save_local()
        return self._save_remote()

    def _roll(self):
        today = self._today()
        if today != self.day:
            self.day, self.base_net, self.events, self.net = today, 0.0, {}, 0.0
            self._have_local = False
            self.load_error = ""

    def record(self, net_profit, event_id=None):
        """Add one broker result once. Pass the broker order ID as event_id for deduplication."""
        with self.lock:
            self._roll()
            key = str(event_id or uuid.uuid4().hex)
            if key in self.events:
                return False
            self.events[key] = round(float(net_profit), 2)
            self._recompute()
            self._save()
            return True

    def record_assumed_loss(self, stake, event_id=None):
        """Count an unverified result/acceptance conservatively, once per request/order ID."""
        return self.record(-abs(float(stake)), event_id=event_id)

    def net_today(self):
        with self.lock:
            self._roll()
            self._refresh_remote()
            return self.net

    def blocked(self, stake_at_risk=0.0):
        """True when daily net, including open stakes, reaches the limit or shared state is unreadable."""
        with self.lock:
            self._roll()
            if self.limit > 0:
                self._refresh_remote()
                if self.load_error:
                    return True
            return self.limit > 0 and (self.net - float(stake_at_risk)) <= -self.limit
