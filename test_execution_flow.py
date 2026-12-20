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


_SIGNAL_COUNTER = 0


def signal(asset="EURUSD"):
    global _SIGNAL_COUNTER
    _SIGNAL_COUNTER += 1
    sig = {"asset": asset, "direction": "call", "strategy": "F", "generation": scanner.STRATEGY_GENERATION,
           "candle_time": int(time.time()) - 5 - _SIGNAL_COUNTER, "expiry_minutes": 2, "price": 1.1}
    decision = types.SimpleNamespace(expiry=2, reason="test", source="test", avoid=False)
    sig["journal_id"] = scanner.JOURNAL.record_signal(sig, {}, decision, 0.5, 1.1, "1m", force=True)
    return sig


class ExecutionFlowTests(unittest.TestCase):
    _real_practice_mode_verified = staticmethod(scanner.practice_mode_verified)

    def setUp(self):
        self.sent = []
        patches = [
            mock.patch.object(scanner, "telegram_send", lambda *a, **k: self.sent.append(a[0]) or True),
            mock.patch.object(scanner, "practice_mode_verified", lambda *a, **k: True),
            mock.patch.object(scanner, "send_session_report_if_ready", lambda: False),
            mock.patch.object(scanner, "set_auto", lambda *a, **k: setattr(scanner, "AUTO_MODE", False) or True),
            mock.patch.object(scanner, "GITHUB_TOKEN", ""),
            mock.patch.object(scanner, "GITHUB_REPOSITORY", ""),
            mock.patch.object(scanner, "JOURNAL_REMOTE_READY", True),
            mock.patch.object(scanner, "JOURNAL_REMOTE_LOAD_ERROR", ""),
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

    def test_closed_batch_archive_is_immutable_and_idempotent(self):
        record = {"batch": 7, "status": "closed", "trades": [{"order_id": "o1", "profit": 0.75}]}
        store = mock.Mock()
        store.load_with_version.side_effect = [(None, None), (record, "sha-v1")]
        with tempfile.TemporaryDirectory() as temp, \
             mock.patch.dict(os.environ, {"STATE_DIR": temp}), \
             mock.patch.object(scanner, "_remote_store", lambda path: store):
            self.assertIsNone(scanner._archive_batch(7, record))
            self.assertTrue(scanner._archive_batch(7, record))
            with self.assertRaisesRegex(RuntimeError, "different content"):
                scanner._archive_batch(7, {**record, "net": 99})
        store.save.assert_called_once_with(record, expected_sha=None)

    def test_scan_decision_telemetry_records_asset_status_and_reason_in_status(self):
        decisions = []
        scanner._append_scan_decision(decisions, "E", "EURUSD", "rejected", "EMA trend conflict",
                                      {"direction": "put", "candle_time": 123, "market_regime": "range",
                                       "expiry_minutes": 2})
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0]["asset"], "EURUSD")
        self.assertEqual(decisions[0]["status"], "rejected")
        self.assertEqual(decisions[0]["reason"], "EMA trend conflict")
        self.assertEqual(decisions[0]["regime"], "range")
        with mock.patch.object(scanner, "LAST_SCAN_DECISIONS", decisions):
            status = scanner.build_status()
        self.assertEqual(status["last_scan"]["decisions"][0]["reason"], "EMA trend conflict")

    def test_no_reply_and_nothing_in_history_is_reported_untracked(self):
        client = FakeClient(delay=60.0, history_rows=[])
        scanner.IQ = client
        with mock.patch.object(scanner, "LATE_RESPONSE_WAIT_SECONDS", 0.3):
            scanner.execute_signal(signal("EURUSD"))
            time.sleep(2.5)
        self.assertEqual(scanner.ORDER_ACCEPTED, 0)
        self.assertTrue(any("ORDER UNKNOWN" in m for m in self.sent))
        self.assertFalse(scanner.TRADE_EXPOSURE.can_open("EURUSD", time.time())[0])  # may still exist at broker
        scanner.LAST_SIGNAL_BY_ASSET.clear()
        self.assertFalse(scanner.execute_signal(signal("EURUSD")))  # no duplicate same-pair order while acceptance is unknown
        self.assertEqual(len(client.calls), 1)
        future = time.time() + scanner.TRADE_EXPOSURE.expiry_seconds + scanner.TRADE_EXPOSURE.expiry_grace_seconds + 1
        self.assertTrue(scanner.TRADE_EXPOSURE.can_open("EURUSD", future)[0])       # release only after expiry grace
        s = scanner.BATCH.summary()                       # unknown outcome = a counted, full-stake loss (never forgotten)
        self.assertEqual((s["accepted"], s["unverified"], s["net"], s["open"]), (1, 1, -1.0, 0))

    def test_order_without_journal_id_is_refused_before_broker_call(self):
        client = FakeClient(); scanner.IQ = client
        sig = signal("EURUSD")
        sig.pop("journal_id", None)
        self.assertFalse(scanner.execute_signal(sig))
        self.assertEqual(client.calls, [])
        self.assertEqual(scanner.BATCH.summary()["accepted"], 0)

    def test_pre_order_journal_write_uses_compare_and_swap(self):
        store = mock.Mock()
        store.load_with_version.return_value = (None, None)
        sig = signal("EURUSD")
        with mock.patch.object(scanner, "GITHUB_TOKEN", "token"), \
             mock.patch.object(scanner, "GITHUB_REPOSITORY", "owner/repo"), \
             mock.patch.object(scanner, "JOURNAL_REMOTE_READY", True), \
             mock.patch.object(scanner, "JOURNAL_REMOTE_LOAD_ERROR", ""), \
             mock.patch.object(scanner, "_remote_store", lambda path: store):
            self.assertTrue(scanner.persist_signal_before_order(sig))
        store.save.assert_called_once()
        self.assertIn("expected_sha", store.save.call_args.kwargs)
        self.assertIsNone(store.save.call_args.kwargs["expected_sha"])

    def test_pre_order_journal_version_conflict_blocks_broker_order(self):
        store = mock.Mock()
        store.load_with_version.return_value = (None, None)
        store.save.side_effect = RuntimeError("shared state file changed since it was read")
        sig = signal("EURUSD")
        client = FakeClient()
        scanner.IQ = client
        with mock.patch.object(scanner, "GITHUB_TOKEN", "token"), \
             mock.patch.object(scanner, "GITHUB_REPOSITORY", "owner/repo"), \
             mock.patch.object(scanner, "JOURNAL_REMOTE_READY", True), \
             mock.patch.object(scanner, "JOURNAL_REMOTE_LOAD_ERROR", ""), \
             mock.patch.object(scanner, "_remote_store", lambda path: store):
            self.assertFalse(scanner.persist_signal_before_order(sig))
            self.assertFalse(scanner.execute_signal(sig))
        self.assertEqual(client.calls, [])

    def test_failed_journal_persistence_refuses_order(self):
        client = FakeClient(); scanner.IQ = client
        with mock.patch.object(scanner, "persist_signal_before_order", lambda sig: False):
            self.assertFalse(scanner.execute_signal(signal("EURUSD")))
        self.assertEqual(client.calls, [])
        self.assertEqual(scanner.BATCH.summary()["accepted"], 0)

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
