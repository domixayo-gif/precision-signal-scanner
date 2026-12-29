"""The scanner must never stay down: it hands over before the 6-hour limit, replaces itself when stuck, and chains on exit."""
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

try:
    import iqoptionapi  # noqa
except ImportError:
    pkg = types.ModuleType("iqoptionapi"); sa = types.ModuleType("iqoptionapi.stable_api")
    sa.IQ_Option = type("IQ_Option", (), {}); const = types.ModuleType("iqoptionapi.constants")
    const.ACTIVES = {}
    sys.modules.update({"iqoptionapi": pkg, "iqoptionapi.stable_api": sa, "iqoptionapi.constants": const})
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())
import keepalive
import scanner

MIN = 60


class Resp:
    def __init__(self, status=204, data=None):
        self.status_code, self._data = status, data or {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("http")


class DecideTests(unittest.TestCase):
    def test_healthy_young_run_does_nothing(self):
        self.assertIsNone(keepalive.decide(60 * MIN, 5, 0))

    def test_handoff_waits_for_a_quiet_moment_then_forces(self):
        self.assertEqual(keepalive.decide(331 * MIN, 5, 0), "handoff")
        self.assertIsNone(keepalive.decide(331 * MIN, 5, 1))          # an order request is in flight: wait
        self.assertEqual(keepalive.decide(346 * MIN, 5, 1), "handoff")  # but never later than 5h45

    def test_handoff_happens_well_before_githubs_350_minute_kill(self):
        self.assertLess(keepalive.HANDOFF_AFTER_S, keepalive.HANDOFF_HARD_S)
        self.assertLessEqual(keepalive.HANDOFF_HARD_S, 349 * MIN - 4 * MIN)

    def test_stuck_loop_is_replaced_after_ten_minutes_and_not_before(self):
        self.assertIsNone(keepalive.decide(60 * MIN, 9 * MIN, 0))
        self.assertEqual(keepalive.decide(60 * MIN, 10 * MIN, 0), "stalled")
        self.assertEqual(keepalive.decide(60 * MIN, 10 * MIN, 3), "stalled")   # stuck even with orders "in flight"

    def test_a_failed_request_is_retried_but_not_spammed(self):
        self.assertIsNone(keepalive.decide(331 * MIN, 5, 0, since_last_dispatch_s=30))
        self.assertEqual(keepalive.decide(331 * MIN, 5, 0, since_last_dispatch_s=130), "handoff")


class DispatchTests(unittest.TestCase):
    def test_posts_a_workflow_dispatch_for_the_scanner_without_leaking_the_token(self):
        calls = []
        ok = keepalive.dispatch_next_run("o/r", "SECRET", "main", post=lambda url, **kw: calls.append((url, kw)) or Resp(204))
        self.assertTrue(ok)
        url, kw = calls[0]
        self.assertTrue(url.endswith("/repos/o/r/actions/workflows/scanner.yml/dispatches"))
        self.assertEqual(kw["json"], {"ref": "main"})
        self.assertNotIn("SECRET", url)

    def test_network_errors_and_missing_credentials_never_raise(self):
        def boom(*a, **k):
            raise ConnectionError("SECRET leaked?")
        self.assertFalse(keepalive.dispatch_next_run("o/r", "SECRET", "main", post=boom))
        self.assertFalse(keepalive.dispatch_next_run("", "", "main"))
        self.assertFalse(keepalive.dispatch_next_run("o/r", "t", "main", post=lambda *a, **k: Resp(403)))


class ChainTests(unittest.TestCase):
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t", "GITHUB_REF_NAME": "main", "GITHUB_RUN_ID": "10"}

    def runs(self, *items):
        return lambda *a, **k: Resp(200, {"workflow_runs": [{"id": i, "status": s} for i, s in items]})

    def test_starts_the_next_run_when_nothing_else_is_active(self):
        posted = []
        out = keepalive.chain_next(self.env, get=self.runs((10, "in_progress"), (9, "completed")),
                                   post=lambda *a, **k: posted.append(1) or Resp(204))
        self.assertIn("dispatched", out)
        self.assertEqual(len(posted), 1)

    def test_does_not_start_a_second_run_when_a_replacement_is_already_active(self):
        posted = []
        out = keepalive.chain_next(self.env, get=self.runs((10, "in_progress"), (11, "queued")),
                                   post=lambda *a, **k: posted.append(1) or Resp(204))
        self.assertIn("already active", out)
        self.assertEqual(posted, [])

    def test_unknown_state_prefers_starting_a_run_over_leaving_the_bot_down(self):
        def down(*a, **k):
            raise ConnectionError()
        posted = []
        out = keepalive.chain_next(self.env, get=down, post=lambda *a, **k: posted.append(1) or Resp(204))
        self.assertIn("dispatched", out)

    def test_no_credentials_is_a_harmless_skip(self):
        self.assertIn("skipped", keepalive.chain_next({}))


class ScannerWiringTests(unittest.TestCase):
    def test_tick_requests_a_replacement_when_the_loop_is_stuck_and_never_touches_orders(self):
        with mock.patch.object(scanner, "PROCESS_STARTED", scanner.time.monotonic() - 3600), \
             mock.patch.object(scanner, "LOOP_PROGRESS_AT", scanner.time.monotonic() - 700), \
             mock.patch.object(scanner, "_KEEPALIVE_LAST", [None]), \
             mock.patch.object(scanner.keepalive, "dispatch_next_run", return_value=True) as dispatch:
            self.assertEqual(scanner.keepalive_tick(), ("stalled", True))
            self.assertIsNone(scanner.keepalive_tick())                       # not repeated within the retry window
            self.assertEqual(dispatch.call_count, 1)

    def test_tick_is_quiet_when_healthy(self):
        with mock.patch.object(scanner, "PROCESS_STARTED", scanner.time.monotonic() - 3600), \
             mock.patch.object(scanner, "LOOP_PROGRESS_AT", scanner.time.monotonic()), \
             mock.patch.object(scanner, "_KEEPALIVE_LAST", [None]), \
             mock.patch.object(scanner.keepalive, "dispatch_next_run") as dispatch:
            self.assertIsNone(scanner.keepalive_tick())
            dispatch.assert_not_called()

    def test_workflow_chains_after_exit_but_not_after_cancel(self):
        text = open(".github/workflows/scanner.yml", encoding="utf-8").read()
        self.assertIn("python keepalive.py chain-next", text)
        self.assertIn("steps.scanner.conclusion != 'cancelled'", text)
        self.assertIn("id: scanner", text)


if __name__ == "__main__":
    unittest.main()
