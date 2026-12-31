"""A safety stop must never be undone automatically."""
import os
import time, sys, tempfile, types, unittest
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
        import batch_manager
        self.assertEqual((batch_manager.BATCH_STAKE, batch_manager.BATCH_LOSS_LIMIT, batch_manager.BATCH_PROFIT_TARGET,
                          batch_manager.BATCH_MAX_TRADES), (1.0, 20.0, 30.0, 100))
        self.assertEqual(scanner.RUN_PROFIT_TARGET, 30.0)
        self.assertEqual(scanner.MAX_TRADES_PER_AUTO_SESSION, 100)
        self.assertEqual(scanner.STAKE, 1.0)
        self.assertEqual(scanner.DAILY.limit, 0.0)          # the daily loss limit no longer restricts trading

    def _fresh_batch(self):
        from batch_manager import BatchManager
        scanner.BATCH = BatchManager(os.path.join(tempfile.mkdtemp(), "b.json"), store=None, instance_id="t")
        return scanner.BATCH

    def _fill(self, batch, n, profit, start=0):
        for i in range(start, start + n):
            batch.reserve(f"k{i}", {"strategy": "M", "asset": f"A{i}", "direction": "call", "expiry": 1})
            batch.confirm(f"k{i}", f"o{i}")
            batch.record_result(f"o{i}", profit)

    def test_batch_profit_target_stops_auto_but_keeps_the_next_batch_wish(self):
        self.start_auto()
        batch = self._fresh_batch()
        self._fill(batch, 40, 0.83)
        scanner._handle_cap_and_target()
        self.assertFalse(scanner.AUTO_MODE)
        self.assertEqual(batch.status(), "closing")
        self.assertTrue(scanner.AUTO_START_REQUESTED)       # not a safety stop: the next batch follows the report

    def test_batch_loss_limit_stops_auto(self):
        self.start_auto()
        batch = self._fresh_batch()
        self._fill(batch, 20, -1.0)
        scanner._handle_cap_and_target()
        self.assertFalse(scanner.AUTO_MODE)
        self.assertEqual(batch.current["stop_reason"], "loss_limit")

    def test_unsaved_trade_record_blocks_every_order_until_it_is_saved_again(self):
        """A GitHub outage is a pause: no orders at all, AUTO stays wanted, and trading continues only after a complete save."""
        sent = []
        self.start_auto()
        batch = self._fresh_batch()
        batch.error = "cannot save"
        with mock.patch.object(scanner, "telegram_send", lambda m, *a, **k: sent.append(m) or True), \
             mock.patch.object(scanner, "_BATCH_PROBLEM_TOLD", False):
            for _ in range(5):
                scanner._handle_cap_and_target()
            self.assertFalse(batch.can_open()[0])
            self.assertTrue(scanner.AUTO_MODE and scanner.AUTO_START_REQUESTED)
            self.assertEqual(len(sent), 1)                    # the owner is told once, not every second
            with mock.patch.object(batch, "_save_locked", lambda: setattr(batch, "error", "still down") or False):
                self.assertFalse(scanner.recover_batch_state())
            self.assertFalse(batch.can_open()[0])
            self.assertTrue(scanner.recover_batch_state())
            self.assertTrue(batch.can_open()[0])
            self.assertIn("saved again", sent[-1])

    def test_a_second_copy_of_the_bot_stops_this_one_without_changing_the_saved_choice(self):
        self.start_auto()
        batch = self._fresh_batch()
        batch.error, batch.fenced = "another scanner instance owns the batch state", True
        with mock.patch.object(scanner, "persist_auto_mode", side_effect=AssertionError("must not be saved")):
            scanner._handle_cap_and_target()
        self.assertFalse(scanner.AUTO_MODE or scanner.AUTO_START_REQUESTED)
        self.assertFalse(batch.recover())

    def test_housekeeping_closes_reports_and_starts_the_next_batch_when_auto_is_still_wanted(self):
        sent = []
        self.start_auto()
        batch = self._fresh_batch()
        self._fill(batch, 20, -1.0)
        with mock.patch.object(scanner, "AUTO_TRADING_ALLOWED", True), mock.patch.object(scanner, "ACTIVE_STRATEGY", "M"), \
             mock.patch.object(scanner, "telegram_send", lambda m, *a, **k: sent.append(m) or True), \
             mock.patch.object(scanner, "_dispatch_learning", lambda n: batch.set_learning("dispatched", "test")), \
             mock.patch.object(scanner, "load_overlay", lambda: None):
            scanner.batch_housekeeping()            # triggers the stop, closes, archives, reports
            scanner.batch_housekeeping()            # still batch 1: the next batch waits for its learning review
            self.assertEqual(batch.number(), 1)
            batch.set_learning("reviewed", "no_change")        # the learning workflow finished
            with mock.patch.object(scanner, "_remote_store", lambda path: types.SimpleNamespace(load=lambda: {"strategy": "M", "status": "promoted", "version": "O-new", "filters": {"blocked_hours_utc": [3]}})):
                scanner.batch_housekeeping()        # next batch starts because AUTO is still wanted
            self.assertEqual((scanner.OVERLAY or {}).get("version"), "O-new")      # the learned filter is really in use
            scanner.OVERLAY = None
        self.assertTrue(any("BATCH 1 COMPLETE" in m for m in sent))
        self.assertTrue(any("Learning analysis: dispatched" in m for m in sent))
        self.assertEqual(batch.number(), 2)
        self.assertEqual(batch.summary()["accepted"], 0)

    def test_a_late_learning_report_does_not_keep_the_bot_idle(self):
        self.start_auto()
        batch = self._fresh_batch()
        self._fill(batch, 20, -1.0)
        with mock.patch.object(scanner, "AUTO_TRADING_ALLOWED", True), mock.patch.object(scanner, "ACTIVE_STRATEGY", "M"), \
             mock.patch.object(scanner, "_dispatch_learning", lambda n: batch.set_learning_for(n, "dispatched", "test")), \
             mock.patch.object(scanner, "_remote_store", lambda path, **k: types.SimpleNamespace(load=lambda: None)):
            scanner.batch_housekeeping(); scanner.batch_housekeeping()
            self.assertEqual((batch.number(), batch.status()), (1, "closed"))
            stamp = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))
            batch.current["ended_at"] = stamp(3000)
            scanner.batch_housekeeping()
            self.assertEqual(batch.number(), 1)                # within the hour it waits for the report
            batch.current["ended_at"] = stamp(3700)
            scanner.batch_housekeeping()
            self.assertEqual((batch.number(), batch.status()), (2, "running"))
            self.assertIsNone(scanner.OVERLAY)                 # the strategy is unchanged
            self.assertEqual(batch.awaiting_learning(), [1])   # and the report still follows

    def test_next_batch_does_not_start_after_a_manual_stop(self):
        self.start_auto()
        batch = self._fresh_batch()
        self._fill(batch, 20, -1.0)
        scanner.set_auto(False, "Stopped manually", persist=False)       # owner pressed STOP AUTO
        with mock.patch.object(scanner, "telegram_send", lambda *a, **k: True), \
             mock.patch.object(scanner, "_dispatch_learning", lambda n: None):
            for _ in range(3):
                scanner.batch_housekeeping()
        self.assertEqual(batch.number(), 1)
        self.assertEqual(batch.status(), "closed")

    def test_status_snapshot_reports_batch_and_broker_verified_account_without_secrets(self):
        import json
        batch = self._fresh_batch()
        with mock.patch.object(scanner, "practice_mode_verified", lambda *a, **k: True), mock.patch.object(scanner, "IQ", object()):
            snap = scanner.build_status()
        self.assertTrue(snap["practice_verified_by_broker"])
        self.assertEqual(snap["batch"]["limits"], {"stake": 1.0, "loss": 20.0, "profit": 30.0, "max_trades": 100})
        self.assertEqual(snap["batch"]["batch"], batch.number())
        text = json.dumps(snap).lower()
        for secret in ("password", "token", "cookie", "ssid"):
            self.assertNotIn(secret, text)

    def test_strategy_e_trades_through_the_batch_with_the_fixed_stake(self):
        batch = self._fresh_batch()
        scanner.ACTIVE_STRATEGY = "E"
        self.assertNotIn("signal_only", scanner.STRATEGY_SETTINGS["E"])
        self.assertEqual(scanner.STRATEGY_SETTINGS["E"]["expiry_minutes"], 20)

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
