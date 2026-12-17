"""A safety stop must never be undone automatically."""
import os, sys, tempfile, types, unittest
from unittest import mock

try:
    import iqoptionapi  # noqa
except ImportError:
    pkg = types.ModuleType("iqoptionapi"); sa = types.ModuleType("iqoptionapi.stable_api")
    sa.IQ_Option = type("IQ_Option", (), {}); const = types.ModuleType("iqoptionapi.constants")
    const.ACTIVES = {}
    sys.modules.update({"iqoptionapi": pkg, "iqoptionapi.stable_api": sa, "iqoptionapi.constants": const})
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())
import scanner

REAL_PERSIST = scanner.persist_auto_mode


class SafetyStopTests(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(scanner, "telegram_send", lambda *a, **k: True),
                  mock.patch.object(scanner, "persist_auto_mode", lambda enabled: True),
                  mock.patch.object(scanner, "send_session_report_if_ready", lambda: False)):
            p.start(); self.addCleanup(p.stop)
        scanner.AUTO_MODE = False
        scanner.AUTO_START_REQUESTED = False
        scanner.SESSION_LEDGER = scanner.SessionLedger()

    def start_auto(self):
        scanner.SESSION_LEDGER = scanner.SessionLedger()
        self.assertTrue(scanner.set_auto(True, "owner START AUTO"))
        self.assertTrue(scanner.AUTO_MODE)

    def test_every_safety_stop_clears_the_resume_flag(self):
        for reason in ("Daily loss limit reached", "3 consecutive order timeouts",
                       "PRACTICE mode could not be verified", "50 accepted trades reached"):
            self.start_auto()
            scanner.set_auto(False, reason, persist=False)   # how the code stops itself today
            self.assertFalse(scanner.AUTO_START_REQUESTED, reason)
            self.assertFalse(scanner.AUTO_MODE, reason)

    def test_main_loop_resume_condition_is_false_after_safety_stop(self):
        self.start_auto()
        scanner.set_auto(False, "Daily loss limit reached", persist=False)
        resume = (scanner.AUTO_START_REQUESTED and not scanner.AUTO_MODE
                  and scanner.AUTO_TRADING_ALLOWED and scanner.ACCOUNT_MODE == "PRACTICE")
        self.assertFalse(resume)

    def test_only_a_connection_drop_may_resume(self):
        self.start_auto()
        scanner.set_auto(False, "Connection lost", persist=False, resumable=True)
        self.assertTrue(scanner.AUTO_START_REQUESTED)

    def test_owner_defaults(self):
        self.assertEqual(scanner.ACCOUNT.daily_profit_target, 30.0)
        self.assertEqual(scanner.ACCOUNT.max_trades_per_day, 200)
        self.assertEqual(scanner.ACCOUNT.daily_loss_limit, 20.0)
        self.assertEqual(scanner.ACCOUNT_MODE, "PRACTICE")
        self.assertEqual(scanner.STAKE, 1.0)

    def test_profit_stop_and_daily_loss_stop_shut_auto_down_for_good(self):
        import tempfile
        from risk_limits import DailyLossTracker
        self.start_auto()
        tracker = DailyLossTracker(os.path.join(tempfile.mkdtemp(), "d.json"), 20, profit_target=30)
        tracker.record(30)
        with mock.patch.object(scanner, "DAILY", tracker):
            scanner._handle_cap_and_target()
        self.assertFalse(scanner.AUTO_MODE); self.assertFalse(scanner.AUTO_START_REQUESTED)
        self.start_auto()
        tracker = DailyLossTracker(os.path.join(tempfile.mkdtemp(), "d.json"), 20)
        tracker.record(-20)
        with mock.patch.object(scanner, "DAILY", tracker):
            scanner._handle_cap_and_target()
        self.assertFalse(scanner.AUTO_MODE); self.assertFalse(scanner.AUTO_START_REQUESTED)

    def test_local_state_blocks_resume_after_safety_stop(self):
        d = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"STATE_DIR": d}):
            self.assertTrue(REAL_PERSIST(True))
            self.assertTrue(scanner._read_local_auto())
            self.assertTrue(REAL_PERSIST(False))       # a safety stop saves OFF
            with mock.patch.object(scanner, "GITHUB_TOKEN", ""):
                scanner.load_auto_mode()
            self.assertFalse(scanner.AUTO_START_REQUESTED)


if __name__ == "__main__":
    unittest.main()
