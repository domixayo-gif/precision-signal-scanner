import unittest
from account_mode import load_account_config, mode_matches, LiveArming, CONFIRM_PHRASE
from risk_limits import DailyLossTracker
import datetime, os, tempfile

FULL_REAL = {"ACCOUNT_MODE": "REAL", "LIVE_TRADING_CONFIRM": CONFIRM_PHRASE, "ORDER_STAKE": "2",
             "LIVE_MAX_STAKE": "5", "DAILY_LOSS_LIMIT": "20"}


class ConfigTests(unittest.TestCase):
    def test_default_is_practice(self):
        cfg = load_account_config({})
        self.assertEqual((cfg.mode, cfg.stake, cfg.is_real), ("PRACTICE", 1.0, False))
        self.assertEqual(cfg.daily_loss_limit, 20.0)   # owner's $20 daily loss limit
        self.assertEqual((cfg.daily_profit_target, cfg.max_trades_per_day), (30.0, 200))

    def test_default_daily_limit_does_not_authorize_real(self):
        env = {k: v for k, v in FULL_REAL.items() if k != "DAILY_LOSS_LIMIT"}
        self.assertFalse(load_account_config(env).is_real)
        self.assertEqual(load_account_config({"DAILY_LOSS_LIMIT": "0"}).daily_loss_limit, 0.0)

    def test_real_needs_every_authorization(self):
        self.assertTrue(load_account_config(FULL_REAL).is_real)
        for missing in ("LIVE_TRADING_CONFIRM", "ORDER_STAKE", "LIVE_MAX_STAKE", "DAILY_LOSS_LIMIT"):
            env = {k: v for k, v in FULL_REAL.items() if k != missing}
            cfg = load_account_config(env)
            self.assertFalse(cfg.is_real, missing)
            self.assertTrue(cfg.warnings, missing)

    def test_wrong_confirm_phrase_or_stake_above_max_fails_closed(self):
        self.assertFalse(load_account_config({**FULL_REAL, "LIVE_TRADING_CONFIRM": "yes"}).is_real)
        self.assertFalse(load_account_config({**FULL_REAL, "ORDER_STAKE": "9"}).is_real)

    def test_garbage_values_never_enable_real(self):
        for value in ("real-ish", "LIVE", "1", "true"):
            self.assertFalse(load_account_config({**FULL_REAL, "ACCOUNT_MODE": value}).is_real)
        self.assertEqual(load_account_config({"ORDER_STAKE": "abc"}).stake, 1.0)
        self.assertEqual(load_account_config({"ORDER_STAKE": "-3"}).stake, 1.0)

    def test_lowercase_real_with_authorization_is_accepted(self):
        self.assertTrue(load_account_config({**FULL_REAL, "ACCOUNT_MODE": " real "}).is_real)

    def test_mode_matching_is_exact_for_real(self):
        self.assertTrue(mode_matches("REAL", "real"))
        self.assertFalse(mode_matches("REAL", "PRACTICE"))
        self.assertFalse(mode_matches("REAL", ""))
        self.assertTrue(mode_matches("PRACTICE", "PRACTICE"))
        self.assertFalse(mode_matches("PRACTICE", "REAL"))


class ArmingTests(unittest.TestCase):
    def test_code_is_single_use_and_expires(self):
        now = [1000.0]
        arming = LiveArming(ttl_seconds=120, clock=lambda: now[0])
        code = arming.request()
        self.assertTrue(arming.confirm(code))
        self.assertFalse(arming.confirm(code))          # single use
        code = arming.request(); now[0] += 121
        self.assertFalse(arming.confirm(code))          # expired
        code = arming.request()
        self.assertFalse(arming.confirm("000000"))
        self.assertFalse(arming.confirm(code))          # a wrong guess burns the code


class DailyLossTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "d.json")
        self.day = [datetime.datetime(2026, 12, 16, 10, tzinfo=datetime.timezone.utc)]

    def tracker(self, limit=5):
        return DailyLossTracker(self.path, limit, clock=lambda: self.day[0])

    def test_blocks_at_limit_including_open_stakes(self):
        t = self.tracker(5)
        t.record(-2); self.assertFalse(t.blocked(2))
        t.record(-1); self.assertTrue(t.blocked(2))      # -3 and 2 still open => -5
        self.assertFalse(t.blocked(0))

    def test_unknown_result_counts_as_loss(self):
        t = self.tracker(5); t.record_assumed_loss(5)
        self.assertTrue(t.blocked(0))

    def test_survives_restart_and_resets_next_day(self):
        self.tracker(5).record(-4)
        self.assertEqual(self.tracker(5).net, -4)
        self.day[0] += datetime.timedelta(days=1)
        self.assertEqual(self.tracker(5).net, 0)

    def test_limit_zero_is_off(self):
        t = self.tracker(0); t.record(-999)
        self.assertFalse(t.blocked(10))


if __name__ == "__main__":
    unittest.main()
