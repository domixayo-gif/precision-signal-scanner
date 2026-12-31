"""Fake-broker tests of scanner.execute_signal. No network, no real broker, no money."""
import os, sys, tempfile, threading, time, types, unittest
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
    return {"asset": asset, "direction": "call", "strategy": "F", "generation": scanner.STRATEGY_GENERATION,
            "candle_time": int(time.time()) - 5, "expiry_minutes": 2, "price": 1.1}


# "place-practice-order" threads are left alone on purpose: the hung-broker tests keep one blocked for many seconds, and
# it only hands a reply to a queue; the threads below are the ones that write to BATCH / AUTO_MODE.
_BOT_THREAD_PREFIXES = ("result-", "reconcile-")


def drain_bot_threads(timeout=15.0):
    """Wait for the scanner's background order/result threads. They write to module-level state (BATCH, AUTO_MODE),
    so one still running when the next test resets that state corrupts it (it can switch AUTO off mid-test)."""
    deadline = time.time() + timeout
    while time.time() < deadline and any(t.is_alive() and t.name.startswith(_BOT_THREAD_PREFIXES)
                                         for t in threading.enumerate()):
        time.sleep(0.01)


class ExecutionFlowTests(unittest.TestCase):
    _real_practice_mode_verified = staticmethod(scanner.practice_mode_verified)

    def setUp(self):
        drain_bot_threads()                  # leftovers from the previous test or module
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
        scanner.ACTIVE_STRATEGY = "F"
        scanner.BROKER_ACTIVE_NAMES = {"EURUSD": "EURUSD-op", "GBPUSD": "GBPUSD-op"}
        scanner.LAST_TURBO_INIT_INFO = {"result": {"turbo": {"actives": {"1": {"name": "front.EURUSD-op", "enabled": True},
                                                                         "2": {"name": "front.GBPUSD-op", "enabled": True}}}}}
        scanner.LAST_SIGNAL_BY_ASSET.clear()
        scanner.TRADE_EXPOSURE = TradeExposureGuard(max_open_trades=3, expiry_seconds=120)
        scanner.SESSION_LEDGER = SessionLedger(); scanner.SESSION_LEDGER.start()
        scanner.ORDER_ACCEPTED = scanner.ORDER_UNKNOWN = 0
        import tempfile as _tf
        from batch_manager import BatchManager as _BM
        scanner.BATCH = _BM(os.path.join(_tf.mkdtemp(), "batch_state.json"), store=None, instance_id="test")
        scanner.OVERLAY = None
        scanner.CONSECUTIVE_ORDER_TIMEOUTS = 0
        self.results = []
        def fake_net(client, order_id, **kw):
            self.results.append(order_id)
            return -1.0   # every trade LOSES
        p = mock.patch.object(scanner, "get_binary_option_net_profit", fake_net)
        p.start(); self.addCleanup(p.stop)
        self.addCleanup(drain_bot_threads)   # runs first (LIFO): threads finish while the mocks are still in place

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
        deadline = time.time() + 6
        while scanner.ORDER_ACCEPTED < 1 and time.time() < deadline:     # late reply arrives (poll: robust on a loaded machine)
            time.sleep(0.05)
        self.assertEqual(scanner.ORDER_ACCEPTED, 1)
        self.assertEqual((scanner.BATCH.summary()["accepted"], scanner.BATCH.current["trades"][0]["state"] in ("open", "lost")), (1, True))
        self.assertIn("4242", [t.order_id for t in scanner.TRADE_EXPOSURE.open_trades.values()] + [str(r) for r in self.results])
        self.assertEqual(scanner.SESSION_LEDGER.accepted, 1)
        self.assertEqual(len(client.calls), 1)                           # never re-sent

    def test_late_rejection_releases_reservation(self):
        client = FakeClient(delay=0.5, reply=(False, "rejected")); scanner.IQ = client
        scanner.execute_signal(signal("EURUSD"))
        self.assertEqual(scanner.BATCH.summary()["accepted"], 1)         # the unknown request is reserved and counted meanwhile
        deadline = time.time() + 6
        while scanner.BATCH.summary()["accepted"] and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(scanner.TRADE_EXPOSURE.can_open("EURUSD", time.time())[0])
        self.assertEqual(scanner.ORDER_ACCEPTED, 0)
        self.assertEqual(scanner.BATCH.summary()["accepted"], 0)         # a provably rejected late reply frees the reservation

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
        s = scanner.BATCH.summary()                       # unknown outcome = a counted, full-stake loss (never forgotten)
        self.assertEqual((s["accepted"], s["unverified"], s["net"], s["open"]), (1, 1, -1.0, 0))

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

    def _broker_says(self, connected, mode):
        client = FakeClient(); scanner.IQ = client
        client.check_connect, client.get_balance_mode = (lambda: connected), (lambda: mode)
        scanner.practice_mode_verified = self._real_practice_mode_verified
        return client

    def test_a_wrong_account_stops_auto_for_good(self):
        for mode in ("REAL", "TOURNAMENT"):
            scanner.AUTO_MODE = True
            client = self._broker_says(True, mode)
            self.assertFalse(scanner.execute_signal(signal("EURUSD")))
            self.assertEqual(client.calls, [])
            self.assertFalse(scanner.AUTO_MODE, mode)
            self.assertIn("AUTO STOPPED", self.sent[-1])

    def test_no_answer_about_the_account_skips_the_order_but_not_auto(self):
        for connected, mode in ((False, "PRACTICE"), (True, None), (True, "")):
            scanner.AUTO_MODE = True
            client = self._broker_says(connected, mode)
            self.assertFalse(scanner.execute_signal(signal("EURUSD")))
            self.assertEqual(client.calls, [])                 # never an order without a confirmed demo account
            self.assertTrue(scanner.AUTO_MODE, (connected, mode))
            self.assertIn("SKIPPED", self.sent[-1])
        self.assertEqual(scanner.BATCH.summary()["accepted"], 0)

    def test_the_last_check_before_sending_follows_the_same_rule(self):
        for second_mode, auto_after in (("", True), ("REAL", False)):
            scanner.AUTO_MODE = True
            client, answers = self._broker_says(True, None), ["PRACTICE"]
            client.get_balance_mode = lambda: answers.pop(0) if answers else second_mode
            self.assertFalse(scanner.execute_signal(signal("EURUSD")))
            self.assertEqual(client.calls, [])
            self.assertEqual(scanner.AUTO_MODE, auto_after)
            self.assertEqual(scanner.BATCH.summary()["accepted"], 0)      # the reservation was given back
            scanner.LAST_SIGNAL_BY_ASSET.clear()

    def test_an_unreadable_balance_is_not_an_empty_account(self):
        for answer in (None, "", float("nan"), OSError("no reply")):
            client = FakeClient(); scanner.IQ = client; scanner.AUTO_MODE = True
            client.get_balance = mock.Mock(side_effect=answer) if isinstance(answer, Exception) else (lambda: answer)
            self.assertFalse(scanner.execute_signal(signal("EURUSD")))
            self.assertEqual(client.calls, [])
            self.assertTrue(scanner.AUTO_MODE)
        client = FakeClient(); scanner.IQ = client
        client.get_balance = lambda: 0.4                       # really not enough for the $1 stake: AUTO stops
        self.assertFalse(scanner.execute_signal(signal("EURUSD")))
        self.assertEqual((client.calls, scanner.AUTO_MODE), ([], False))

    def test_a_slow_save_never_leads_to_a_late_entry(self):
        client = FakeClient(); scanner.IQ = client
        sig = signal("EURUSD"); clock = [sig["candle_time"] + 5.0]
        real_reserve = scanner.BATCH.reserve
        def slow_reserve(*a, **k):
            clock[0] += 120; return real_reserve(*a, **k)
        class FakeTime:
            def __getattr__(self, name): return getattr(time, name)
            def time(self): return clock[0]
        with mock.patch.object(scanner, "time", FakeTime()), mock.patch.object(scanner.BATCH, "reserve", slow_reserve):
            self.assertFalse(scanner.execute_signal(sig))
        self.assertEqual(client.calls, [])
        self.assertEqual(scanner.BATCH.summary()["accepted"], 0)
        self.assertTrue(scanner.AUTO_MODE)

    def test_batch_loss_limit_blocks_orders(self):
        scanner.BATCH.reserve("seed", {"strategy": "F", "asset": "X", "direction": "call", "expiry": 1})
        scanner.BATCH.confirm("seed", "o-seed")
        for n in range(20):
            if n:
                scanner.BATCH.reserve(f"s{n}", {"strategy": "F", "asset": "X", "direction": "call", "expiry": 1})
                scanner.BATCH.confirm(f"s{n}", f"o{n}")
            scanner.BATCH.record_result("o-seed" if n == 0 else f"o{n}", -1.0)
        self.assertEqual(scanner.BATCH.summary()["net"], -20.0)
        client = FakeClient(); scanner.IQ = client
        self.assertFalse(scanner.execute_signal(signal("EURUSD")))
        self.assertEqual(client.calls, [])

    def test_end_to_end_every_trade_loses_stops_at_20_with_a_flat_1_dollar_stake(self):
        client = FakeClient(reply=(True, 5000)); scanner.IQ = client
        ids = iter(range(5000, 6000))
        client.buy_by_raw_expirations = lambda stake, *a: (client.calls.append(stake), (True, next(ids)))[1]
        placed = 0
        for i in range(60):
            deadline = time.time() + 5
            while scanner.TRADE_EXPOSURE.count(time.time()) > 0 and time.time() < deadline:
                time.sleep(0.01)                     # let the previous result thread finish
            sig = signal("EURUSD" if i % 2 else "GBPUSD")
            sig["candle_time"] = int(time.time()) - 5 - i      # a fresh candle each time
            placed += bool(scanner.execute_signal(sig))
            scanner._handle_cap_and_target()
        deadline = time.time() + 5
        while scanner.BATCH.open_stake() and time.time() < deadline:
            time.sleep(0.01)
        s = scanner.BATCH.summary()
        self.assertEqual((s["accepted"], s["losses"], s["net"]), (20, 20, -20.0))
        self.assertEqual(len(client.calls), 20)
        self.assertEqual(set(client.calls), {1.0})           # never a different stake after losses: no martingale
        self.assertEqual(scanner.BATCH.current["stop_reason"], "loss_limit")
        self.assertIn(s["status"], ("closing",))

    def test_unreadable_batch_state_blocks_orders(self):
        scanner.BATCH.error = "shared state unreadable"
        client = FakeClient(); scanner.IQ = client
        self.assertFalse(scanner.execute_signal(signal("EURUSD")))
        self.assertEqual(client.calls, [])

    def test_strategy_e_signal_places_a_fixed_stake_order_and_is_recorded_in_the_batch(self):
        scanner.ACTIVE_STRATEGY = "E"
        client = FakeClient(reply=(True, 888)); scanner.IQ = client
        self.assertTrue(scanner.execute_signal(dict(signal("EURUSD"), strategy="E", expiry_minutes=2)))
        t = scanner.BATCH.current["trades"][0]
        self.assertEqual((t["order_id"], t["stake"], t["strategy"], t["expiry"]), ("888", 1.0, "E", 2))
        self.assertEqual(set(client.calls), {1.0})

    def test_accepted_order_is_recorded_in_the_batch_with_a_fixed_stake(self):
        client = FakeClient(reply=(True, 777)); scanner.IQ = client
        self.assertTrue(scanner.execute_signal(signal("EURUSD")))
        t = scanner.BATCH.current["trades"][0]
        self.assertEqual((t["order_id"], t["stake"], t["strategy"]), ("777", 1.0, "F"))
        self.assertEqual(scanner.BATCH.summary()["accepted"], 1)

    def test_rejected_order_does_not_count_against_the_batch(self):
        client = FakeClient(reply=(False, "asset closed")); scanner.IQ = client
        self.assertFalse(scanner.execute_signal(signal("EURUSD")))
        self.assertEqual(scanner.BATCH.summary()["accepted"], 0)
        self.assertEqual(scanner.BATCH.open_stake(), 0.0)

    def test_learned_filter_can_only_skip_a_signal(self):
        import strategy_overlay
        scanner.OVERLAY = strategy_overlay.parse_overlay(
            {"strategy": "F", "status": "promoted", "version": "V-1", "filters": {"blocked_assets": ["EURUSD"]}}, "F")
        client = FakeClient(reply=(True, 5)); scanner.IQ = client
        self.assertFalse(scanner.execute_signal(signal("EURUSD")))
        self.assertEqual(client.calls, [])
        self.assertEqual(scanner.BATCH.summary()["accepted"], 0)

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
