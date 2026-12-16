"""Fake-broker tests of scanner.execute_signal. No network, no real broker, no money."""
import os, sys, tempfile, time, types, unittest
from unittest import mock

try:
    import iqoptionapi  # noqa
except ImportError:  # CI installs it; stub for offline runs
    pkg = types.ModuleType("iqoptionapi"); sa = types.ModuleType("iqoptionapi.stable_api")
    sa.IQ_Option = type("IQ_Option", (), {}); const = types.ModuleType("iqoptionapi.constants")
    const.ACTIVES = {}
    sys.modules.update({"iqoptionapi": pkg, "iqoptionapi.stable_api": sa, "iqoptionapi.constants": const})

os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())
import scanner
from execution_guard import TradeExposureGuard
from session_reporting import SessionLedger


class FakeClient:
    def __init__(self, delay=0.0, reply=(True, 1001), history_rows=None):
        self.delay, self.reply, self.calls = delay, reply, []
        self.api = types.SimpleNamespace(
            timesync=types.SimpleNamespace(server_timestamp=1_800_000_000.0),
            get_options_v2_data={"msg": {"closed_options": history_rows or []}})
        snapshot = {"msg": {"closed_options": history_rows or []}}
        self.api.get_options_v2 = lambda *a, **k: setattr(self.api, "get_options_v2_data", snapshot)

    def get_balance(self): return 1000.0
    def buy_by_raw_expirations(self, stake, asset, direction, option_type, expiry):
        self.calls.append(stake)
        time.sleep(self.delay)
        return self.reply


def signal(asset="EURUSD"):
    return {"asset": asset, "direction": "call", "strategy": "E", "generation": scanner.STRATEGY_GENERATION,
            "candle_time": int(time.time()) - 5, "expiry_minutes": 2, "price": 1.1}


class ExecutionFlowTests(unittest.TestCase):
    _real_practice_mode_verified = staticmethod(scanner.practice_mode_verified)

    def setUp(self):
        self.sent = []
        patches = [
            mock.patch.object(scanner, "telegram_send", lambda *a, **k: self.sent.append(a[0]) or True),
            mock.patch.object(scanner, "practice_mode_verified", lambda *a, **k: True),
            mock.patch.object(scanner, "send_session_report_if_ready", lambda: False),
            mock.patch.object(scanner, "set_auto", lambda *a, **k: setattr(scanner, "AUTO_MODE", False) or True),
            mock.patch.object(scanner, "ORDER_REQUEST_TIMEOUT", 0.2),
            mock.patch.object(scanner, "LATE_RESPONSE_WAIT_SECONDS", 1),
            mock.patch.object(scanner, "HISTORY_SETTLE_SECONDS", -119),
            mock.patch.object(scanner, "HISTORY_LOCK_WAIT_SECONDS", 0.1),
        ]
        for p in patches:
            p.start(); self.addCleanup(p.stop)
        scanner.AUTO_TRADING_ALLOWED = True
        scanner.AUTO_MODE = True
        scanner.ACTIVE_STRATEGY = "E"
        scanner.BROKER_ACTIVE_NAMES = {"EURUSD": "EURUSD-op", "GBPUSD": "GBPUSD-op"}
        scanner.LAST_TURBO_INIT_INFO = {"result": {"turbo": {"actives": {"1": {"name": "front.EURUSD-op", "enabled": True},
                                                                         "2": {"name": "front.GBPUSD-op", "enabled": True}}}}}
        scanner.LAST_SIGNAL_BY_ASSET.clear()
        scanner.TRADE_EXPOSURE = TradeExposureGuard(max_open_trades=3, expiry_seconds=120)
        scanner.SESSION_LEDGER = SessionLedger(); scanner.SESSION_LEDGER.start()
        scanner.AUTO_SESSION_ACCEPTED = scanner.ORDER_ACCEPTED = scanner.ORDER_UNKNOWN = 0
        scanner.CONSECUTIVE_ORDER_TIMEOUTS = 0
        self.results = []
        def fake_net(client, order_id, **kw):
            self.results.append(order_id)
            return -1.0   # every trade LOSES
        p = mock.patch.object(scanner, "get_binary_option_net_profit", fake_net)
        p.start(); self.addCleanup(p.stop)

    def run_signals(self, client, assets):
        scanner.IQ = client
        outcomes = []
        for asset in assets:
            outcomes.append(scanner.execute_signal(signal(asset)))
        return outcomes

    def test_stake_never_changes_after_losses(self):
        client = FakeClient(reply=(True, 5))
        for i, asset in enumerate(["EURUSD", "GBPUSD", "EURUSD", "GBPUSD"]):
            client.reply = (True, 100 + i)
            scanner.LAST_SIGNAL_BY_ASSET.clear()
            scanner.TRADE_EXPOSURE = TradeExposureGuard(max_open_trades=3, expiry_seconds=120)
            scanner.IQ = client
            scanner.execute_signal(signal(asset))
            time.sleep(0.1)  # let the background tracker record the loss
        self.assertEqual(client.calls, [scanner.STAKE] * 4)
        self.assertEqual(scanner.SESSION_LEDGER.losses, 4)

    def test_no_follow_up_order_after_loss(self):
        client = FakeClient(reply=(True, 777))
        scanner.IQ = client
        self.assertTrue(scanner.execute_signal(signal("EURUSD")))
        time.sleep(0.2)
        self.assertEqual(len(client.calls), 1)          # a loss placed no second order
        self.assertEqual(scanner.SESSION_LEDGER.losses, 1)

    def test_main_thread_not_blocked_waiting_for_result(self):
        slow = mock.patch.object(scanner, "get_binary_option_net_profit", lambda *a, **k: time.sleep(2) or 0.8)
        slow.start(); self.addCleanup(slow.stop)
        client = FakeClient(reply=(True, 5)); scanner.IQ = client
        started = time.time()
        scanner.execute_signal(signal("EURUSD"))
        self.assertLess(time.time() - started, 1.0)

    def test_late_acceptance_is_tracked_and_asset_stays_reserved(self):
        client = FakeClient(delay=0.5, reply=(True, 4242)); scanner.IQ = client
        self.assertFalse(scanner.execute_signal(signal("EURUSD")))      # timed out at 0.2 s
        self.assertEqual(scanner.ORDER_UNKNOWN, 1)
        self.assertFalse(scanner.TRADE_EXPOSURE.can_open("EURUSD", time.time())[0])  # reserved
        time.sleep(0.9)                                                  # late reply arrives
        self.assertEqual(scanner.ORDER_ACCEPTED, 1)
        self.assertIn("4242", [t.order_id for t in scanner.TRADE_EXPOSURE.open_trades.values()] + [str(r) for r in self.results])
        self.assertEqual(scanner.SESSION_LEDGER.accepted, 1)
        self.assertEqual(len(client.calls), 1)                           # never re-sent

    def test_late_rejection_releases_reservation(self):
        client = FakeClient(delay=0.5, reply=(False, "rejected")); scanner.IQ = client
        scanner.execute_signal(signal("EURUSD"))
        time.sleep(0.9)
        self.assertTrue(scanner.TRADE_EXPOSURE.can_open("EURUSD", time.time())[0])
        self.assertEqual(scanner.ORDER_ACCEPTED, 0)

    def test_no_reply_found_in_broker_history(self):
        rows = [{"id": [9001], "amount": scanner.STAKE, "direction": "call",
                 "created": time.time(), "win_amount": 0.0}]
        client = FakeClient(delay=60.0, history_rows=rows)
        scanner.IQ = client
        with mock.patch.object(scanner, "LATE_RESPONSE_WAIT_SECONDS", 0.3):
            scanner.execute_signal(signal("EURUSD"))
            time.sleep(2.5)
        self.assertEqual(scanner.ORDER_ACCEPTED, 1)
        self.assertEqual(scanner.SESSION_LEDGER.accepted, 1)

    def test_no_reply_and_nothing_in_history_is_reported_untracked(self):
        client = FakeClient(delay=60.0, history_rows=[])
        scanner.IQ = client
        with mock.patch.object(scanner, "LATE_RESPONSE_WAIT_SECONDS", 0.3):
            scanner.execute_signal(signal("EURUSD"))
            time.sleep(2.5)
        self.assertEqual(scanner.ORDER_ACCEPTED, 0)
        self.assertTrue(any("ORDER UNKNOWN" in m for m in self.sent))
        self.assertTrue(scanner.TRADE_EXPOSURE.can_open("EURUSD", time.time())[0])

    def test_orders_off_places_nothing(self):
        scanner.AUTO_TRADING_ALLOWED = False
        client = FakeClient(); scanner.IQ = client
        self.assertFalse(scanner.execute_signal(signal("EURUSD")))
        self.assertEqual(client.calls, [])

    def test_practice_check_failure_blocks_order(self):
        client = FakeClient(); scanner.IQ = client
        with mock.patch.object(scanner, "practice_mode_verified", lambda *a, **k: False):
            self.assertFalse(scanner.execute_signal(signal("EURUSD")))
        self.assertEqual(client.calls, [])

    def test_daily_loss_limit_blocks_orders(self):
        import tempfile, os
        from risk_limits import DailyLossTracker
        d = tempfile.mkdtemp()
        tracker = DailyLossTracker(os.path.join(d, "x.json"), 3)
        tracker.record(-3)
        with mock.patch.object(scanner, "DAILY", tracker):
            client = FakeClient(); scanner.IQ = client
            self.assertFalse(scanner.execute_signal(signal("EURUSD")))
        self.assertEqual(client.calls, [])

    def test_real_mode_with_wrong_broker_account_places_nothing(self):
        # Scanner expects REAL but the broker reports PRACTICE: the real mode check must refuse.
        client = FakeClient(); scanner.IQ = client
        client.check_connect = lambda: True
        client.get_balance_mode = lambda: "PRACTICE"
        patches = [mock.patch.object(scanner, "ACCOUNT_MODE", "REAL")]
        for p in patches: p.start(); self.addCleanup(p.stop)
        scanner.practice_mode_verified = self._real_practice_mode_verified
        self.assertFalse(scanner.practice_mode_verified())

    def test_same_candle_is_never_sent_twice(self):
        client = FakeClient(reply=(True, 11)); scanner.IQ = client
        sig = signal("EURUSD")
        self.assertTrue(scanner.execute_signal(dict(sig)))
        scanner.TRADE_EXPOSURE.complete("11")
        self.assertFalse(scanner.execute_signal(dict(sig)))
        self.assertEqual(len(client.calls), 1)


if __name__ == "__main__":
    unittest.main()
