import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from remote_state import StateVersionConflict
from risk_limits import DailyLossTracker


class Clock:
    def __init__(self, day="2026-12-18"):
        self.value = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)

    def __call__(self):
        return self.value

    def advance(self, days=1):
        from datetime import timedelta
        self.value += timedelta(days=days)


class VersionedStore:
    def __init__(self):
        self.data = None
        self.version = None
        self.conflict_once = False

    def load_with_version(self):
        return (json.loads(json.dumps(self.data)) if self.data is not None else None), self.version

    def load(self):
        return self.load_with_version()[0]

    def save(self, data, expected_sha=None):
        if self.conflict_once:
            self.conflict_once = False
            self.data = {"schema": 2, "day": data["day"], "base_net": 0.0,
                         "events": [{"id": "external-order", "net": -1.0}], "net": -1.0}
            self.version = "external-v2"
            raise StateVersionConflict("changed")
        if expected_sha != self.version:
            raise StateVersionConflict("changed")
        self.data = json.loads(json.dumps(data))
        self.version = "v1" if self.version is None else self.version + "-next"
        return True


class FailingStore:
    def load_with_version(self):
        raise RuntimeError("GitHub unavailable")


class DailyLossTrackerTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.clock = Clock()

    def tracker(self, name, store=None, limit=2.0):
        return DailyLossTracker(os.path.join(self.root, name + ".json"), limit,
                                clock=self.clock, store=store)

    def test_same_order_result_is_counted_once(self):
        tracker = self.tracker("one")
        self.assertTrue(tracker.record(-1.0, event_id="order:123"))
        self.assertFalse(tracker.record(-1.0, event_id="order:123"))
        self.assertEqual(tracker.net_today(), -1.0)

    def test_two_scanner_instances_merge_distinct_order_events(self):
        store = VersionedStore()
        first, second = self.tracker("first", store), self.tracker("second", store)
        first.record(-1.0, event_id="order:1")
        second.record(-1.0, event_id="order:2")
        self.assertEqual(second.net_today(), -2.0)
        self.assertTrue(first.blocked())

    def test_duplicate_order_event_across_instances_is_not_double_counted(self):
        store = VersionedStore()
        first, second = self.tracker("first", store), self.tracker("second", store)
        first.record(-1.0, event_id="order:1")
        second.record(-1.0, event_id="order:1")
        self.assertEqual(second.net_today(), -1.0)

    def test_compare_and_swap_conflict_reloads_and_merges_other_writer(self):
        store = VersionedStore()
        tracker = self.tracker("one", store)
        store.conflict_once = True
        tracker.record(-1.0, event_id="local-order")
        self.assertEqual(tracker.net_today(), -2.0)
        self.assertEqual(len(store.data["events"]), 2)

    def test_unreadable_shared_daily_state_blocks_when_limit_is_active(self):
        tracker = self.tracker("one", FailingStore(), limit=2.0)
        self.assertTrue(tracker.blocked())
        self.assertIn("GitHub unavailable", tracker.load_error)

    def test_daily_roll_resets_events_for_the_new_utc_day(self):
        store = VersionedStore()
        tracker = self.tracker("one", store)
        tracker.record(-1.0, event_id="order:old")
        self.clock.advance()
        self.assertEqual(tracker.net_today(), 0.0)
        self.assertFalse(tracker.blocked())

    def test_legacy_net_snapshot_is_loaded_as_base_net(self):
        store = VersionedStore()
        store.data = {"day": "2026-12-18", "net": -3.0}
        store.version = "legacy"
        tracker = self.tracker("one", store, limit=2.0)
        self.assertEqual(tracker.net_today(), -3.0)
        self.assertTrue(tracker.blocked())


if __name__ == "__main__":
    unittest.main()
