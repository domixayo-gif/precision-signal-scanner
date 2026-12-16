import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta

from batch_state import BatchState


class MemoryStore:
    def __init__(self, value=None):
        self.value = value
    def load(self):
        return self.value
    def save(self, value):
        self.value = json.loads(json.dumps(value))
        return True


class BatchStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "batch.json")
        self.now = datetime(2026, 12, 16, tzinfo=timezone.utc)
        self.store = MemoryStore()
        self.batch = BatchState(self.path, store=self.store, clock=lambda: self.now)

    def tearDown(self):
        self.tmp.cleanup()

    def test_limits_are_per_batch_not_per_calendar_day(self):
        self.assertTrue(self.batch.start_batch())
        self.batch.record_result(-19.0)
        self.now += timedelta(days=1)
        self.assertFalse(self.batch.blocked(0))
        self.batch.record_result(-1.0)
        self.assertTrue(self.batch.blocked(0))

    def test_profit_target_and_trade_cap(self):
        self.batch.start_batch()
        for _ in range(100):
            self.batch.record_accepted()
        self.assertTrue(self.batch.cap_reached())
        self.batch.record_result(30.0)
        self.assertTrue(self.batch.target_reached())

    def test_unknown_result_counts_as_loss(self):
        self.batch.start_batch()
        self.batch.record_assumed_loss(1.0)
        self.assertEqual(self.batch.net, -1.0)

    def test_batch_number_increments_only_after_finish(self):
        self.batch.start_batch()
        self.batch.record_accepted()
        restarted = BatchState(self.path, store=self.store, clock=lambda: self.now)
        self.assertTrue(restarted.start_batch())
        self.assertEqual(restarted.batch_number, 1)
        self.assertEqual(restarted.accepted, 1)
        restarted.finish("test stop")
        restarted.start_batch()
        self.assertEqual(restarted.batch_number, 2)
        self.assertEqual(restarted.accepted, 0)
        self.assertEqual(restarted.net, 0.0)

    def test_remote_state_failure_fails_closed(self):
        class BrokenStore:
            def load(self):
                raise RuntimeError("offline")
        broken = BatchState(self.path, store=BrokenStore())
        self.assertTrue(broken.blocked(0))
        self.assertFalse(broken.start_batch())

    def test_open_stake_is_included_in_loss_guard(self):
        self.batch.start_batch()
        self.batch.record_result(-19.0)
        self.assertTrue(self.batch.blocked(1.0))
        self.assertFalse(self.batch.blocked(0.5))


if __name__ == "__main__":
    unittest.main()
