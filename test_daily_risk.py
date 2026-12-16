"""Daily risk limits: $20 loss stop, $30 profit stop, 200-trade cap; latched, persisted, fail-closed; learning cannot touch them."""
import datetime, glob, os, re, sys, tempfile, types, unittest
from unittest import mock

try:
    import iqoptionapi  # noqa
except ImportError:
    pkg = types.ModuleType("iqoptionapi"); sa = types.ModuleType("iqoptionapi.stable_api")
    sa.IQ_Option = type("IQ_Option", (), {}); const = types.ModuleType("iqoptionapi.constants")
    const.ACTIVES = {}
    sys.modules.update({"iqoptionapi": pkg, "iqoptionapi.stable_api": sa, "iqoptionapi.constants": const})
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())

from account_mode import load_account_config
from risk_limits import DailyLossTracker
from learning import safety

REPO = os.path.dirname(os.path.abspath(__file__))


class MemStore:
    def __init__(self, data=None, fail_load=False, fail_save=False):
        self.data, self.fail_load, self.fail_save = data, fail_load, fail_save
    def load(self):
        if self.fail_load: raise RuntimeError("network down")
        return self.data
    def save(self, d):
        if self.fail_save: raise RuntimeError("save failed")
        self.data = dict(d)


class DailyRiskTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "d.json")
        self.day = [datetime.datetime(2026, 12, 16, 10, tzinfo=datetime.timezone.utc)]

    def t(self, store=None, path=None, **kw):
        kw.setdefault("profit_target", 30); kw.setdefault("max_trades", 200)
        return DailyLossTracker(path or self.path, 20, clock=lambda: self.day[0], store=store, **kw)

    def test_owner_defaults(self):
        cfg = load_account_config({})
        self.assertEqual((cfg.mode, cfg.stake, cfg.daily_loss_limit, cfg.daily_profit_target, cfg.max_trades_per_day),
                         ("PRACTICE", 1.0, 20.0, 30.0, 200))

    def test_loss_stop_at_20_including_open_stakes(self):
        t = self.t(); t.record(-17)
        self.assertEqual(t.stop_reason(2), "")             # -17 with 2 open stakes could still end at -19
        self.assertEqual(t.stop_reason(3), "daily_loss_limit")
        t.record(-3)
        self.assertEqual(t.stop_reason(), "daily_loss_limit")

    def test_profit_stop_at_30_is_latched_even_if_net_falls_back(self):
        t = self.t(); t.record(29.5)
        self.assertEqual(t.stop_reason(), "")
        t.record(1)
        self.assertEqual(t.stop_reason(), "daily_profit_target")
        t.record(-5)                                        # a late result must not re-open trading
        self.assertEqual(t.stop_reason(), "daily_profit_target")

    def test_financial_stops_fire_before_the_trade_cap(self):
        t = self.t()
        for _ in range(20):
            self.assertTrue(t.reserve_trade()); t.record(-1)
        self.assertEqual((t.trades, t.stop_reason()), (20, "daily_loss_limit"))
        self.assertFalse(t.reserve_trade())

    def test_trade_cap_200(self):
        t = self.t()
        for i in range(200):
            self.assertTrue(t.reserve_trade(), i)
            t.record(0.85 if i % 2 else -1.0)               # net stays inside both limits
            self.assertEqual(t.stop_reason(), "" if i < 199 else "max_trades_per_day", i)
        self.assertFalse(t.reserve_trade())
        self.assertEqual(t.trades, 200)

    def test_release_gives_back_a_trade_the_broker_never_created(self):
        t = self.t(); t.reserve_trade(); t.release_trade()
        self.assertEqual(t.trades, 0)

    def test_restart_does_not_reset_loss_profit_or_trades_local_file(self):
        t = self.t()
        for _ in range(7): t.reserve_trade()
        t.record(-20)
        r = self.t()
        self.assertEqual((r.net, r.trades, r.stop_reason()), (-20.0, 7, "daily_loss_limit"))
        self.assertFalse(r.reserve_trade())

    def test_restart_with_no_local_file_uses_shared_state(self):
        store = MemStore()
        a = self.t(store); a.reserve_trade(); a.record(30)
        b = self.t(store, path=os.path.join(self.dir, "fresh.json"))
        self.assertEqual((b.net, b.trades, b.stop_reason()), (30.0, 1, "daily_profit_target"))

    def test_worse_of_local_and_shared_state_wins(self):
        store = MemStore({"day": "2026-12-16", "net": -5, "trades": 3})
        t = self.t(store); t.record(-1)
        t2 = self.t(MemStore({"day": "2026-12-16", "net": 2, "trades": 1}))
        self.assertEqual((t2.net, t2.trades), (-6.0, 3))   # local -6/3 vs shared +2/1: the worse net, the higher count

    def test_new_utc_day_starts_clean_but_never_mid_day(self):
        t = self.t(); t.record(-20)
        self.day[0] += datetime.timedelta(hours=5)          # 15:00 same day: a restart does not clear it
        self.assertEqual(self.t().stop_reason(), "daily_loss_limit")
        self.day[0] += datetime.timedelta(hours=10)         # next UTC day
        fresh = self.t()
        self.assertEqual((fresh.stop_reason(), fresh.net, fresh.trades), ("", 0.0, 0))

    def test_unreadable_shared_state_fails_closed_then_recovers(self):
        store = MemStore(fail_load=True)
        t = self.t(store)
        self.assertEqual(t.stop_reason(), "daily state unreadable")
        store.fail_load = False
        t._last_retry = -1e9
        self.assertEqual(t.stop_reason(), "")

    def test_order_refused_when_the_counter_cannot_be_persisted(self):
        t = self.t(MemStore(fail_save=True))
        self.assertFalse(t.reserve_trade())
        self.assertEqual(t.trades, 0)

    def test_corrupt_local_state_does_not_crash(self):
        open(self.path, "w").write("{not json")
        self.assertEqual(self.t().stop_reason(), "")


class ScannerEnforcementTests(unittest.TestCase):
    def setUp(self):
        import scanner
        self.sc = scanner
        for p in (mock.patch.object(scanner, "telegram_send", lambda *a, **k: True),
                  mock.patch.object(scanner, "persist_auto_mode", lambda e: True),
                  mock.patch.object(scanner, "send_session_report_if_ready", lambda: False)):
            p.start(); self.addCleanup(p.stop)
        scanner.AUTO_MODE = False; scanner.AUTO_START_REQUESTED = False
        scanner.SESSION_LEDGER = scanner.SessionLedger()
        self.tracker = DailyLossTracker(os.path.join(tempfile.mkdtemp(), "d.json"), 20, profit_target=30, max_trades=200)
        p = mock.patch.object(scanner, "DAILY", self.tracker); p.start(); self.addCleanup(p.stop)

    def test_scanner_is_wired_to_practice_and_owner_limits(self):
        sc = self.sc
        self.assertEqual(sc.ACCOUNT_MODE, "PRACTICE"); self.assertFalse(sc.ACCOUNT.is_real)
        self.assertEqual(sc.STAKE, 1.0)
        self.assertEqual((sc.ACCOUNT.daily_loss_limit, sc.ACCOUNT.daily_profit_target, sc.ACCOUNT.max_trades_per_day), (20.0, 30.0, 200))

    def test_loss_stop_turns_auto_off_and_start_is_refused_for_the_day(self):
        sc = self.sc
        self.assertTrue(sc.set_auto(True, "test"))
        self.tracker.record(-20)
        self.assertEqual(sc._handle_cap_and_target(), "daily_loss_limit")
        self.assertFalse(sc.AUTO_MODE); self.assertFalse(sc.AUTO_START_REQUESTED)
        self.assertFalse(sc.set_auto(True, "try to resume"))
        self.assertFalse(sc.AUTO_MODE)

    def test_profit_stop_turns_auto_off_and_blocks_resume(self):
        sc = self.sc
        self.assertTrue(sc.set_auto(True, "test"))
        self.tracker.record(30)
        self.assertEqual(sc._handle_cap_and_target(), "daily_profit_target")
        self.assertFalse(sc.AUTO_MODE)
        self.assertFalse(sc.set_auto(True, "again"))

    def test_execute_signal_places_no_order_after_a_stop(self):
        import time
        sc = self.sc
        sc.set_auto(True, "test"); sc.ACTIVE_STRATEGY = "M"
        self.tracker.record(-20)
        broker = mock.MagicMock()
        sig = {"strategy": "M", "asset": "EURUSD", "direction": "call", "candle_time": int(time.time()),
               "generation": sc.STRATEGY_GENERATION, "_auto_generation": sc.AUTO_SESSION_GENERATION}
        with mock.patch.object(sc, "IQ", broker):
            self.assertFalse(sc.execute_signal(sig))
        self.assertFalse(any("buy" in c[0] for c in broker.method_calls), broker.method_calls)
        self.assertEqual(self.tracker.trades, 0)

    def test_trade_cap_blocks_orders_in_scanner(self):
        import time
        sc = self.sc
        sc.set_auto(True, "test"); sc.ACTIVE_STRATEGY = "M"
        self.tracker.trades = 200
        broker = mock.MagicMock()
        sig = {"strategy": "M", "asset": "EURUSD", "direction": "call", "candle_time": int(time.time()),
               "generation": sc.STRATEGY_GENERATION, "_auto_generation": sc.AUTO_SESSION_GENERATION}
        with mock.patch.object(sc, "IQ", broker):
            self.assertFalse(sc.execute_signal(sig))
        self.assertFalse(any("buy" in c[0] for c in broker.method_calls))
        self.assertFalse(sc.AUTO_MODE)

    def test_connection_drop_resumes_but_never_past_a_daily_stop(self):
        sc = self.sc
        sc.set_auto(True, "test")
        sc.set_auto(False, "Connection lost", persist=False, resumable=True)
        self.assertTrue(sc.AUTO_START_REQUESTED)
        self.tracker.record(-20)
        self.assertFalse(sc.set_auto(True, "restored after reconnect", persist=False))

    def test_no_tournament_in_workflows_or_scanner_commands(self):
        for path in glob.glob(os.path.join(REPO, ".github", "workflows", "*.yml")):
            self.assertNotIn("tournament", open(path, encoding="utf-8").read().lower(), path)
        self.assertIsNone(self.sc.parse_strategy_command("TOURNAMENT"))
        self.assertEqual(sorted(self.sc.STRATEGY_SETTINGS), ["B", "F", "M"])

    def test_real_money_cannot_be_enabled_by_mode_alone(self):
        self.assertFalse(load_account_config({"ACCOUNT_MODE": "REAL"}).is_real)


class LearningCannotTouchRiskTests(unittest.TestCase):
    def test_protected_parameters_are_rejected_by_the_whitelist(self):
        for key in ("stake", "daily_loss_limit", "daily_profit_target", "max_trades_per_day", "trade_cap", "martingale",
                    "grid", "account_mode", "live_trading", "real", "iq_password", "auth_token", "max_stake"):
            with self.assertRaises(safety.SafetyViolation, msg=key):
                safety.validate_params({key: 1})

    def test_invariants_match_the_owner_limits_and_catch_drift(self):
        self.assertEqual(safety.INVARIANTS, {"stake": 1.0, "daily_loss_limit": 20.0, "profit_stop": 30.0, "trade_cap": 200,
                                             "martingale": False, "real_money": False})
        self.assertEqual(safety.verify_scanner_invariants(REPO), [])
        with tempfile.TemporaryDirectory() as d:
            for name in ("account_mode.py", "scanner.py"):
                text = open(os.path.join(REPO, name), encoding="utf-8").read()
                text = text.replace("DEFAULT_MAX_TRADES_PER_DAY = 200", "DEFAULT_MAX_TRADES_PER_DAY = 2000")
                text = text.replace("DEFAULT_DAILY_LOSS_LIMIT = 20.0", "DEFAULT_DAILY_LOSS_LIMIT = 200.0")
                open(os.path.join(d, name), "w", encoding="utf-8").write(text)
            problems = safety.verify_scanner_invariants(d)
            self.assertTrue(any("200" in p or "$20" in p or "trade cap" in p for p in problems), problems)

    def test_learning_package_never_imports_or_writes_the_risk_modules(self):
        for path in glob.glob(os.path.join(REPO, "learning", "*.py")):
            text = open(path, encoding="utf-8").read()
            if os.path.basename(path) == "safety.py":
                continue   # read-only verification of the source text
            self.assertFalse(re.search(r"(?m)^\s*(import|from)\s+(scanner|account_mode|risk_limits|runtime_safety|iqoptionapi)", text), path)
            for protected in ("account_mode.py", "risk_limits.py", "scanner.py", "daily_pnl.json", "auto_mode.json"):
                self.assertNotIn(protected, text, f"{path} references {protected}")

    def test_safety_module_only_reads_protected_files(self):
        text = open(os.path.join(REPO, "learning", "safety.py"), encoding="utf-8").read()
        self.assertNotRegex(text, r"open\([^)]*['\"][wa]b?['\"]")


if __name__ == "__main__":
    unittest.main()
