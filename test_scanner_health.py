import unittest
from datetime import datetime, timezone

from scanner_health import is_stale

NOW = datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc)


class HealthTests(unittest.TestCase):
    def test_fresh_heartbeat_is_not_stale(self):
        self.assertFalse(is_stale("2026-12-17T12:57:00+00:00", "2026-12-17T10:00:00Z", NOW))

    def test_old_heartbeat_on_an_old_run_is_stale(self):
        self.assertTrue(is_stale("2026-12-17T12:14:57.402504+00:00", "2026-12-17T12:04:22Z", NOW))

    def test_young_run_is_never_judged(self):
        self.assertFalse(is_stale("2026-12-17T11:00:00+00:00", "2026-12-17T12:50:00Z", NOW))

    def test_unreadable_input_never_triggers_a_restart(self):
        for bad in (None, "", "garbage", 5):
            self.assertFalse(is_stale(bad, "2026-12-17T10:00:00Z", NOW))
            self.assertFalse(is_stale("2026-12-17T10:00:00Z", bad, NOW))


if __name__ == "__main__":
    unittest.main()
