"""Read-only consumer of the learning system's verified filters.

The learning loop (learning/live.py) may promote RESTRICTIVE filters per strategy: blocked regimes, blocked UTC hours,
blocked assets, a minimum confidence. This module fetches the promoted set, re-validates it with the same whitelist the
learner uses, and answers one question per signal: "is this signal blocked?".

Safety properties (all tested):
  * a filter can only block a signal; it can never create, resize or re-time a trade, and it has no access to stake,
    expiry, account mode, credentials or any daily limit;
  * anything unreadable, unknown, malformed or not `promoted` is ignored, so the strategy runs exactly as coded;
  * a blocked signal is still journalled by the scanner (so the learner keeps getting unbiased evidence for rollback).
"""
import logging
import threading
import time

from learning.safety import SafetyViolation, validate_live_filters

STRATEGIES = ("B", "M", "F")


class LearnedFilters:
    def __init__(self, store=None, clock=time.time, refresh_seconds=3600):
        self.store, self.clock, self.refresh_seconds = store, clock, refresh_seconds
        self.filters = {}          # strategy -> {"version": str, "filters": dict}
        self.last_refresh, self.error = 0.0, ""
        self._lock = threading.Lock()

    def load_data(self, data):
        """Accept a parsed active_filters.json; keep only valid, promoted, whitelisted entries."""
        good = {}
        entries = (data or {}).get("strategies", {}) if isinstance(data, dict) else {}
        if not isinstance(entries, dict):
            entries = {}
        for strategy, entry in entries.items():
            try:
                if strategy not in STRATEGIES or not isinstance(entry, dict) or entry.get("status") != "promoted":
                    continue
                good[strategy] = {"version": str(entry.get("version", ""))[:40], "filters": validate_live_filters(entry.get("filters"))}
            except (SafetyViolation, TypeError, ValueError, AttributeError) as exc:
                logging.warning("Ignoring learned filters for %s: %s", strategy, exc)
        with self._lock:
            self.filters = good
        return good

    def refresh(self):
        if self.store is None:
            return False
        self.last_refresh = self.clock()
        try:
            self.load_data(self.store.load())
            self.error = ""
            return True
        except Exception as exc:     # network / auth / parse: keep what we had (still only restrictive)
            self.error = str(exc)[:160]
            logging.warning("Could not refresh learned filters: %s", self.error)
            return False

    def refresh_async_if_due(self):
        if self.store is not None and self.clock() - self.last_refresh >= self.refresh_seconds:
            self.last_refresh = self.clock()
            threading.Thread(target=self.refresh, daemon=True, name="learned-filters").start()

    def check(self, strategy, asset, regime, hour_utc, confidence):
        """Return (blocked, reason, version)."""
        with self._lock:
            entry = self.filters.get(str(strategy))
        if not entry:
            return False, "", ""
        f, version = entry["filters"], entry["version"]
        if asset in f["blocked_assets"]:
            return True, f"asset {asset} blocked", version
        if hour_utc in f["blocked_hours_utc"]:
            return True, f"UTC hour {hour_utc} blocked", version
        if regime in f["blocked_regimes"]:
            return True, f"regime {regime} blocked", version
        if confidence is not None and float(confidence) < f["min_confidence"]:
            return True, f"confidence {float(confidence):.2f} < {f['min_confidence']}", version
        return False, "", version
