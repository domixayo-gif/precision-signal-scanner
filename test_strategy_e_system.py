"""End-to-end evidence for Strategy E and the learning loop: selection, signals, execution, learning triggers,
GitHub 409 persistence and fail-closed behaviour. No network, no broker, no money."""
import json, os, random, sys, tempfile, threading, time, types, unittest
from unittest import mock

try:
    import iqoptionapi  # noqa
except ImportError:
    pkg = types.ModuleType("iqoptionapi"); sa = types.ModuleType("iqoptionapi.stable_api")
    sa.IQ_Option = type("IQ_Option", (), {}); const = types.ModuleType("iqoptionapi.constants")
    const.ACTIVES = {}
    sys.modules.update({"iqoptionapi": pkg, "iqoptionapi.stable_api": sa, "iqoptionapi.constants": const})
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())

import batch_manager as bm
import remote_state
import scanner
import strategy_overlay
import ema_strategy
from batch_manager import BatchManager
from remote_state import GitHubFileStore
from signal_journal import SignalJournal
import test_execution_flow
from test_execution_flow import FakeClient
_FlowSetup = test_execution_flow.ExecutionFlowTests.setUp

from test_remote_state import FakeHttp, Resp


# ------------------------------------------------------------------ realistic E candles (found by search, see test below)
def trend_candles(n, seed, drift, noise, last_start):
    rng, price, out = random.Random(seed), 1.1, []
    for i in range(n):
        o = price; c = o + drift + rng.gauss(0, noise); price = c
        out.append({"open": o, "close": c, "high": max(o, c) + abs(rng.gauss(0, noise / 2)),
                    "low": min(o, c) - abs(rng.gauss(0, noise / 2)), "from": last_start - 60 * (n - i)})
    return out


def five_minute(c):
    return [{"open": c[j]["open"], "close": c[j + 4]["close"], "high": max(x["high"] for x in c[j:j + 5]),
             "low": min(x["low"] for x in c[j:j + 5]), "from": c[j]["from"]} for j in range(0, len(c) - 4, 5)]


UP = dict(seed=0, k=426, drift=4e-5, noise=1.5e-4)        # call signal on the last closed candle
DOWN = dict(seed=0, k=460, drift=-5e-5, noise=1.5e-4)     # put signal


def feed_for(case):
    now = int(time.time()); last_start = now - now % 60
    closed = trend_candles(800, case["seed"], case["drift"], case["noise"], last_start)[:case["k"]]
    # re-time so the final closed candle ends exactly where the forming one starts
    shift = last_start - (closed[-1]["from"] + 60)
    closed = [dict(c, **{"from": c["from"] + shift}) for c in closed]
    forming = {"open": closed[-1]["close"], "close": closed[-1]["close"], "high": closed[-1]["close"],
               "low": closed[-1]["close"], "from": last_start}
    five = five_minute(closed)
    def fetch(asset, timeframe=60, count=60):
        return closed + [forming] if timeframe == 60 else five
    return fetch, closed, five


class StrategyESignalTests(unittest.TestCase):
    def test_original_ema_rules_generate_valid_call_and_put_signals(self):
        for case, direction in ((UP, "call"), (DOWN, "put")):
            _, closed, five = feed_for(case)
            signal, why = ema_strategy.calculate_signal("EURUSD", closed, 60, five)
            self.assertIsNotNone(signal, why)
            self.assertEqual(signal["direction"], direction)
            self.assertGreaterEqual(signal["adx14"], ema_strategy.ADX_MIN)

    def test_rules_were_not_weakened(self):
        self.assertEqual((ema_strategy.ADX_MIN, ema_strategy.CHOP_MAX, ema_strategy.MAX_EXTENSION_ATR,
                          ema_strategy.PULLBACK_TOLERANCE_ATR, ema_strategy.MIN_CANDLES), (20.0, 61.8, 0.85, 0.20, 260))


class StrategyEPipelineTests(unittest.TestCase):
    def setUp(self):
        _FlowSetup(self)
        scanner.ACTIVE_STRATEGY = "E"
        scanner.JOURNAL = SignalJournal(os.path.join(tempfile.mkdtemp(), "j.json"))
        scanner.EXPIRY_EVIDENCE = None
        for q in (scanner.EXECUTION_QUEUE, scanner.SCAN_RESULTS_QUEUE):
            while not q.empty():
                q.get_nowait()

    def scan(self, case):
        fetch, _, _ = feed_for(case)
        with mock.patch.object(scanner, "fetch_candles", fetch), mock.patch.object(scanner, "get_asset_names", lambda: ["EURUSD"]), \
             mock.patch.object(scanner, "ensure_connection", lambda: True), mock.patch.object(scanner, "REQUEST_PAUSE_SECONDS", 0), \
             mock.patch.object(scanner.EMA_TRADE_HISTORY, "record_scan_summary", lambda **k: None):
            scanner.IQ = object(); scanner.ASSET_CURSOR = 0; scanner.SCAN_IN_PROGRESS = True
            scanner.scan_indicator_market(False, True, "E", scanner.STRATEGY_GENERATION, scanner.AUTO_SESSION_GENERATION)

    def test_e_is_selectable_through_the_normal_mechanism_and_turns_auto_off(self):
        self.assertEqual(scanner.parse_strategy_command("E"), "E")
        self.assertEqual(scanner.parse_strategy_command("E - EMA"), "E")
        scanner.ACTIVE_STRATEGY = "M"
        with mock.patch.object(scanner, "persist_active_strategy", lambda s: True), mock.patch.object(scanner, "persist_auto_mode", lambda e: True):
            scanner.AUTO_MODE = True
            self.assertTrue(scanner.select_strategy("E"))
        self.assertEqual(scanner.ACTIVE_STRATEGY, "E")
        self.assertFalse(scanner.AUTO_MODE)                      # selecting never starts trading
        s = scanner.STRATEGY_SETTINGS["E"]
        self.assertEqual((s["expiry_minutes"], s["scan_interval_seconds"], s["lookback"]), (2, 30, 300))
        self.assertNotIn("signal_only", s)

    def test_a_valid_e_signal_is_journaled_queued_and_executed_with_a_fixed_stake(self):
        self.scan(UP)
        found = scanner.EXECUTION_QUEUE.get_nowait()
        self.assertEqual((found["strategy"], found["direction"], found["expiry_minutes"]), ("E", "call", 2))
        self.assertIn(found["journal_id"], scanner.JOURNAL.pending)
        client = FakeClient(reply=(True, 4242)); scanner.IQ = client
        self.assertTrue(scanner.execute_signal(found))
        trade = scanner.BATCH.current["trades"][0]
        self.assertEqual((trade["strategy"], trade["stake"], trade["order_id"]), ("E", 1.0, "4242"))
        deadline = time.time() + 5
        while scanner.BATCH.open_stake() and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(scanner.BATCH.summary()["losses"], 1)    # result reached the batch record
        self.assertEqual(set(client.calls), {1.0})

    def test_a_put_signal_is_executed_as_put(self):
        self.scan(DOWN)
        self.assertEqual(scanner.EXECUTION_QUEUE.get_nowait()["direction"], "put")

    def test_a_learned_filter_is_actually_used_by_e(self):
        self.scan(UP)
        found = scanner.EXECUTION_QUEUE.get_nowait()
        hour = time.gmtime(found["candle_time"]).tm_hour
        doc = {"strategy": "E", "status": "promoted", "version": "O-test", "filters": {"blocked_hours_utc": [hour]}}
        scanner.OVERLAY = strategy_overlay.parse_overlay(doc, "E")
        client = FakeClient(); scanner.IQ = client
        self.assertFalse(scanner.execute_signal(found))
        self.assertEqual(client.calls, [])                       # blocked: no order
        self.assertEqual(scanner.BATCH.summary()["accepted"], 0)
        scanner.OVERLAY = strategy_overlay.parse_overlay(dict(doc, filters={"blocked_hours_utc": [(hour + 5) % 24]}), "E")
        self.assertTrue(scanner.execute_signal(dict(found)))     # a different hour does not block it

    def test_other_strategies_and_limits_are_untouched(self):
        for key, name in (("B", "Breakout"), ("M", "Momentum"), ("F", "Fusion")):
            self.assertIn(name, scanner.STRATEGY_SETTINGS[key]["name"])
            self.assertNotIn("signal_only", scanner.STRATEGY_SETTINGS[key])
        self.assertEqual((bm.BATCH_STAKE, bm.BATCH_LOSS_LIMIT, bm.BATCH_PROFIT_TARGET, bm.BATCH_MAX_TRADES, bm.PRACTICE_ONLY),
                         (1.0, 20.0, 30.0, 100, True))


# ------------------------------------------------------------------ learning trigger after EVERY batch
class LearningTriggerTests(unittest.TestCase):
    def make_closed(self, stop):
        path = os.path.join(tempfile.mkdtemp(), "b.json")
        m = BatchManager(path, store=None, archive=lambda n, r: None, instance_id="t")
        n = 0
        while not m.evaluate() and n < 130:
            ok, _ = m.reserve(f"k{n}", {"strategy": "E", "asset": f"A{n}", "direction": "call", "expiry": 2, "journal_id": f"j{n}"})
            m.confirm(f"k{n}", f"o{n}")
            win = {"loss_limit": False, "profit_target": True, "trade_cap": None}[stop]
            profit = -1.0 if win is False else (0.83 if win else (0.83 if n % 2 == 0 else -1.0))
            if stop == "trade_cap" and n % 3 == 2:
                profit = 0.0                                     # keeps P/L inside the limits for 100 trades
            m.record_result(f"o{n}", profit); n += 1
        m.finalize()
        return m

    def setUp(self):
        scanner._LEARNING_INFLIGHT.clear()
        self.posts = []
        self.addCleanup(scanner._LEARNING_INFLIGHT.clear)

    def dispatch_all(self, m, fail=False):
        def post(url, **kw):
            self.posts.append(url)
            if fail:
                raise RuntimeError("actions unavailable")
            return types.SimpleNamespace(raise_for_status=lambda: None)
        threads_before = {t.name for t in threading.enumerate()}
        with mock.patch.object(scanner, "BATCH", m), mock.patch.object(scanner.requests, "post", post), \
             mock.patch.object(scanner, "GITHUB_TOKEN", "x"), mock.patch.object(scanner, "GITHUB_REPOSITORY", "o/r"):
            scanner.learning_housekeeping()
            for t in threading.enumerate():
                if t.name == "learning-dispatch":
                    t.join(5)

    def test_every_stop_reason_leads_to_one_learning_dispatch_after_archiving(self):
        for stop in ("loss_limit", "profit_target", "trade_cap"):
            scanner._LEARNING_INFLIGHT.clear(); self.posts.clear()
            m = self.make_closed(stop)
            self.assertEqual(m.current["stop_reason"], stop)
            self.assertEqual(m.current["learning"]["status"], "pending")
            self.dispatch_all(m)
            self.assertEqual(self.posts, [], f"{stop}: not archived yet, so no review may be requested")
            self.assertTrue(m.archive_closed())
            self.dispatch_all(m)
            self.assertEqual(len(self.posts), 1, stop)
            self.assertEqual(m.current["learning"]["status"], "dispatched")
            self.dispatch_all(m)
            self.assertEqual(len(self.posts), 1, f"{stop}: duplicate dispatch")

    def test_an_unfinished_batch_never_triggers_learning(self):
        m = BatchManager(os.path.join(tempfile.mkdtemp(), "b.json"), store=None, archive=lambda n, r: None, instance_id="t")
        m.reserve("k0", {"strategy": "E", "asset": "A", "direction": "call", "expiry": 2, "journal_id": "j"})
        self.dispatch_all(m)
        self.assertEqual(self.posts, [])

    def test_a_failed_dispatch_is_retried_later_and_never_changes_the_results(self):
        m = self.make_closed("loss_limit"); m.archive_closed()
        before = (m.summary()["accepted"], m.summary()["net"], json.dumps(m.current["trades"], sort_keys=True))
        self.dispatch_all(m, fail=True)
        self.assertEqual(m.current["learning"]["status"], "pending")
        self.assertIn("retrying", m.current["learning"]["detail"])
        self.dispatch_all(m)                                      # too soon: no hammering
        self.assertEqual(len(self.posts), 1)
        scanner._LEARNING_INFLIGHT[1] -= scanner.LEARNING_RETRY_SECONDS + 1
        self.dispatch_all(m)
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(m.current["learning"]["status"], "dispatched")
        after = (m.summary()["accepted"], m.summary()["net"], json.dumps(m.current["trades"], sort_keys=True))
        self.assertEqual(before, after)

    def test_a_review_that_never_appears_is_requested_again_after_a_long_wait(self):
        m = self.make_closed("profit_target"); m.archive_closed()
        self.dispatch_all(m)
        scanner._LEARNING_INFLIGHT[1] -= scanner.LEARNING_STALE_SECONDS + 1
        self.dispatch_all(m)
        self.assertEqual(len(self.posts), 2)

    def test_the_scheduled_cycle_is_kept_as_a_backup(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".github", "workflows", "learning.yml")) as handle:
            text = handle.read()
        self.assertIn('cron: "40 */6 * * *"', text)
        self.assertIn("workflow_dispatch", text)
        self.assertIn("cancel-in-progress: false", text)         # reviews queue, never overlap

    def test_learning_only_reviews_closed_batches(self):
        from learning import strategy_review as sr
        d = tempfile.mkdtemp(); bd = os.path.join(d, "batches"); os.makedirs(bd)
        with open(os.path.join(bd, "batch-0001.json"), "w") as h:
            json.dump({"batch": 1, "status": "running", "stop_reason": "loss_limit", "trades": []}, h)
        out = sr.review_pending_batches(os.path.join(d, "ls"), bd, [], repo_dir=os.path.dirname(os.path.abspath(__file__)))
        self.assertEqual(out["reviewed"], [])


# ------------------------------------------------------------------ GitHub 409 persistence
class Put409Http(FakeHttp):
    """Every PUT returns 409 `conflicts` times first (the branch moved), and records overlapping writes."""
    def __init__(self, conflicts=0):
        super().__init__({}, put_codes=[409] * conflicts + [200])
        self.active = self.max_active = 0
        self.guard = threading.Lock()

    def put(self, url, headers=None, json=None, timeout=None):
        with self.guard:
            self.active += 1; self.max_active = max(self.max_active, self.active)
        time.sleep(0.01)
        try:
            return super().put(url, headers=headers, json=json, timeout=timeout)
        finally:
            with self.guard:
                self.active -= 1


class JournalPreOrderPersistenceTests(unittest.TestCase):
    def test_concurrent_pre_order_writes_publish_complete_non_stale_snapshots(self):
        journal = SignalJournal(os.path.join(tempfile.mkdtemp(), "journal.json"), expiries=(2,), max_per_hour=0)
        decision = types.SimpleNamespace(expiry=2, reason="test", source="test", avoid=False)
        signals = []
        for asset, stamp in (("EURUSD", 1000), ("GBPUSD", 2000)):
            sig = {"strategy": "E", "asset": asset, "direction": "call", "candle_time": stamp}
            sig["journal_id"] = journal.record_signal(sig, {"regime": "trend"}, decision, 0.5, 1.1, "1m", now=1200 + stamp, force=True)
            signals.append(sig)

        class Store:
            def __init__(self):
                self.active = 0
                self.max_active = 0
                self.snapshots = []
                self.guard = threading.Lock()
            def save(self, snapshot):
                with self.guard:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                time.sleep(0.02)
                self.snapshots.append(snapshot)
                with self.guard:
                    self.active -= 1
                return True

        store = Store()
        errors = []
        def persist(sig):
            try:
                if not scanner.persist_signal_before_order(sig):
                    errors.append("persistence refused")
            except Exception as exc:
                errors.append(str(exc))
        with mock.patch.object(scanner, "JOURNAL", journal), mock.patch.object(scanner, "GITHUB_TOKEN", "token"), \
             mock.patch.object(scanner, "GITHUB_REPOSITORY", "owner/repo"), mock.patch.object(scanner, "JOURNAL_REMOTE_READY", True), mock.patch.object(scanner, "JOURNAL_REMOTE_LOAD_ERROR", ""), mock.patch.object(scanner, "_remote_store", lambda path: store):
            threads = [threading.Thread(target=persist, args=(sig,)) for sig in signals]
            [thread.start() for thread in threads]
            [thread.join(5) for thread in threads]
        self.assertEqual(errors, [])
        self.assertEqual(store.max_active, 1)
        self.assertEqual(len(store.snapshots), 2)
        self.assertTrue(all(len(snap["pending"]) == 2 for snap in store.snapshots))


    def test_remote_journal_is_restored_synchronously_before_orders(self):
        source = SignalJournal(os.path.join(tempfile.mkdtemp(), "source.json"), expiries=(2,), max_per_hour=0)
        decision = types.SimpleNamespace(expiry=2, reason="test", source="test", avoid=False)
        sig = {"strategy": "E", "asset": "EURUSD", "direction": "call", "candle_time": 1000}
        jid = source.record_signal(sig, {"regime": "trend"}, decision, 0.5, 1.1, "1m", now=1200, force=True)
        shard = source.snapshot()
        target = SignalJournal(os.path.join(tempfile.mkdtemp(), "target.json"), expiries=(2,), max_per_hour=0)

        class Store:
            def __init__(self): self.loads = 0
            def load(self):
                self.loads += 1
                return shard

        store = Store()
        with mock.patch.object(scanner, "JOURNAL", target), mock.patch.object(scanner, "GITHUB_TOKEN", "token"), \
             mock.patch.object(scanner, "GITHUB_REPOSITORY", "owner/repo"), mock.patch.object(scanner, "_remote_store", lambda path: store):
            self.assertTrue(scanner.load_remote_journal())
        self.assertEqual(store.loads, 4)  # initial restore plus version-safe pre-AUTO publication
        self.assertIn(jid, target.pending)

    def test_startup_repairs_batch_order_mapping_before_auto_is_allowed(self):
        now = int(time.time())
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        source = SignalJournal(os.path.join(tempfile.mkdtemp(), "source.json"), expiries=(2,), max_per_hour=0)
        decision = types.SimpleNamespace(expiry=2, reason="test", source="test", avoid=False)
        sig = {"strategy": "E", "asset": "EURUSD", "direction": "call", "candle_time": now - 60}
        jid = source.record_signal(sig, {"regime": "trend"}, decision, 0.5, 1.1, "1m", now=now, force=True)
        shard = source.snapshot(day)
        target = SignalJournal(os.path.join(tempfile.mkdtemp(), "target.json"), expiries=(2,), max_per_hour=0)

        class VersionedStore:
            def __init__(self, data):
                self.data, self.version = data, "v1" if data is not None else None
            def load_with_version(self):
                return (json.loads(json.dumps(self.data)) if self.data is not None else None), self.version
            def save(self, data, expected_sha=None):
                if expected_sha != self.version:
                    raise RuntimeError("unexpected version conflict in test store")
                self.data = json.loads(json.dumps(data))
                self.version = (self.version or "v0") + "-next"
                return True

        stores = {}
        def store_for(path):
            if path not in stores:
                stores[path] = VersionedStore(shard if path == f"journal/{day}.json" else None)
            return stores[path]
        batch = {"journal_id": jid, "order_id": "broker-1", "state": "won",
                 "expiry": 2, "stake": 1.0, "profit": 0.83,
                 "reserved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))}
        with mock.patch.object(scanner, "BATCH", types.SimpleNamespace(current={"trades": [batch]})), \
             mock.patch.object(scanner, "JOURNAL", target), \
             mock.patch.object(scanner, "GITHUB_TOKEN", "token"), \
             mock.patch.object(scanner, "GITHUB_REPOSITORY", "owner/repo"), \
             mock.patch.object(scanner, "_remote_store", store_for):
            self.assertTrue(scanner.load_remote_journal())
        repaired = target.get_row(jid)["trade"]
        self.assertEqual((repaired["order_id"], repaired["outcome"], repaired["net"]),
                         ("broker-1", "WIN", 0.83))
        self.assertTrue(scanner.JOURNAL_REMOTE_READY)
        self.assertTrue(stores[f"journal/{day}.json"].data["pending"][0]["trade"]["order_id"] == "broker-1")

    def test_missing_batch_journal_row_blocks_auto_even_in_local_only_mode(self):
        target = SignalJournal(os.path.join(tempfile.mkdtemp(), "target.json"), expiries=(2,), max_per_hour=0)
        batch = {"journal_id": "missing-row", "order_id": "broker-1", "state": "open",
                 "expiry": 2, "stake": 1.0, "profit": None, "reserved_at": "2026-12-18T10:00:00Z"}
        with mock.patch.object(scanner, "BATCH", types.SimpleNamespace(current={"trades": [batch]})), \
             mock.patch.object(scanner, "JOURNAL", target), \
             mock.patch.object(scanner, "GITHUB_TOKEN", ""), \
             mock.patch.object(scanner, "GITHUB_REPOSITORY", ""), \
             mock.patch.object(scanner, "telegram_send", lambda *a, **k: True):
            self.assertFalse(scanner.load_remote_journal())
            self.assertFalse(scanner.set_auto(True, persist=False))
        self.assertFalse(scanner.JOURNAL_REMOTE_READY)
        self.assertIn("missing", scanner.JOURNAL_REMOTE_LOAD_ERROR)

    def test_auto_queue_is_blocked_when_remote_journal_is_not_ready(self):
        generation = scanner.AUTO_SESSION_GENERATION
        with mock.patch.object(scanner, "AUTO_MODE", True), mock.patch.object(scanner, "GITHUB_TOKEN", "token"), \
             mock.patch.object(scanner, "GITHUB_REPOSITORY", "owner/repo"), mock.patch.object(scanner, "JOURNAL_REMOTE_READY", False), \
             mock.patch.object(scanner, "JOURNAL_REMOTE_LOAD_ERROR", "remote read failed"):
            self.assertFalse(scanner.queue_auto_signal({"asset": "EURUSD"}, expected_generation=generation))

    def test_auto_start_is_refused_when_remote_journal_is_not_ready(self):
        with mock.patch.object(scanner, "AUTO_MODE", False), mock.patch.object(scanner, "GITHUB_TOKEN", "token"), \
             mock.patch.object(scanner, "GITHUB_REPOSITORY", "owner/repo"), mock.patch.object(scanner, "JOURNAL_REMOTE_READY", False), \
             mock.patch.object(scanner, "JOURNAL_REMOTE_LOAD_ERROR", "remote read failed"), mock.patch.object(scanner, "telegram_send", lambda *a, **k: True):
            self.assertFalse(scanner.set_auto(True, persist=False))
            self.assertFalse(scanner.AUTO_MODE)

    def test_journal_publication_does_not_overwrite_remote_before_restore(self):
        journal = SignalJournal(os.path.join(tempfile.mkdtemp(), "journal.json"), expiries=(2,), max_per_hour=0)
        decision = types.SimpleNamespace(expiry=2, reason="test", source="test", avoid=False)
        sig = {"strategy": "E", "asset": "EURUSD", "direction": "call", "candle_time": 1000}
        journal.record_signal(sig, {}, decision, 0.5, 1.1, "1m", now=1200, force=True)
        class Store:
            def save(self, snapshot): raise AssertionError("must not overwrite before restore")
        with mock.patch.object(scanner, "JOURNAL", journal), mock.patch.object(scanner, "GITHUB_TOKEN", "token"), \
             mock.patch.object(scanner, "GITHUB_REPOSITORY", "owner/repo"), mock.patch.object(scanner, "JOURNAL_REMOTE_READY", False), \
             mock.patch.object(scanner, "JOURNAL_REMOTE_LOAD_ERROR", "remote read failed"), mock.patch.object(scanner, "_remote_store", lambda path: Store()):
            scanner.publish_journal()
        self.assertTrue(journal.dirty)

    def test_remote_restore_failure_blocks_order_persistence(self):
        journal = SignalJournal(os.path.join(tempfile.mkdtemp(), "journal.json"), expiries=(2,), max_per_hour=0)
        decision = types.SimpleNamespace(expiry=2, reason="test", source="test", avoid=False)
        sig = {"strategy": "E", "asset": "EURUSD", "direction": "call", "candle_time": 1000}
        sig["journal_id"] = journal.record_signal(sig, {}, decision, 0.5, 1.1, "1m", now=1200, force=True)
        class BrokenStore:
            def load(self): raise RuntimeError("remote read failed")
        with mock.patch.object(scanner, "JOURNAL", journal), mock.patch.object(scanner, "GITHUB_TOKEN", "token"), \
             mock.patch.object(scanner, "GITHUB_REPOSITORY", "owner/repo"), mock.patch.object(scanner, "JOURNAL_REMOTE_READY", True), mock.patch.object(scanner, "JOURNAL_REMOTE_LOAD_ERROR", ""), mock.patch.object(scanner, "_remote_store", lambda path: BrokenStore()):
            self.assertFalse(scanner.load_remote_journal())
            self.assertFalse(scanner.persist_signal_before_order(sig))
            self.assertTrue(scanner.JOURNAL_REMOTE_LOAD_ERROR)

class Persistence409Tests(unittest.TestCase):
    def store(self, http, path="batch_state.json"):
        return GitHubFileStore("t", "o/r", "bot-state", path, http=http, sleep=lambda s: None)

    def test_several_conflicts_in_a_row_are_survived(self):
        http = Put409Http(conflicts=4)
        self.assertTrue(self.store(http).save({"seq": 1}))
        self.assertEqual(len(http.puts), 5)

    def test_a_persistent_conflict_raises_so_the_caller_fails_closed(self):
        http = Put409Http(conflicts=50)
        with self.assertRaises(RuntimeError):
            self.store(http).save({"seq": 1})
        self.assertEqual(len(http.puts), remote_state.SAVE_ATTEMPTS)

    def test_writes_from_different_threads_never_overlap(self):
        http = Put409Http()
        errors = []
        def work(i):
            try:
                self.store(http, f"f{i}.json").save({"i": i})
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(http.max_active, 1)                     # one commit to the branch at a time
        self.assertEqual(len(http.puts), 8)

    def test_batch_state_fails_closed_when_the_shared_store_cannot_be_written(self):
        http = Put409Http(conflicts=99)
        m = BatchManager(os.path.join(tempfile.mkdtemp(), "b.json"), store=self.store(http), instance_id="a")
        ok, why = m.reserve("k0", {"strategy": "E", "asset": "A", "direction": "call", "expiry": 2, "journal_id": "j"})
        self.assertFalse(ok)
        self.assertTrue(m.error)
        self.assertEqual(m.can_open()[0], False)                 # no order can be placed while state cannot be saved
        self.assertEqual(m.summary()["accepted"], 0)

    def test_a_conflict_that_clears_loses_nothing(self):
        http = Put409Http(conflicts=2)
        m = BatchManager(os.path.join(tempfile.mkdtemp(), "b.json"), store=self.store(http), instance_id="a")
        ok, why = m.reserve("k0", {"strategy": "E", "asset": "A", "direction": "call", "expiry": 2, "journal_id": "j"})
        self.assertTrue(ok, why)
        self.assertFalse(m.error)

    def test_instance_fencing_still_blocks_a_second_scanner(self):
        shared = {}
        class Mem:
            def load(self): return json.loads(json.dumps(shared)) if shared else None
            def save(self, d): shared.clear(); shared.update(json.loads(json.dumps(d))); return True
        a = BatchManager(os.path.join(tempfile.mkdtemp(), "a.json"), store=Mem(), instance_id="A")
        b = BatchManager(os.path.join(tempfile.mkdtemp(), "b.json"), store=Mem(), instance_id="B")   # a newer scanner claims the state
        ok, _ = a.reserve("k1", {"strategy": "E", "asset": "A", "direction": "call", "expiry": 2, "journal_id": "j"})
        self.assertFalse(ok)
        self.assertTrue(a.fenced)


if __name__ == "__main__":
    unittest.main()
