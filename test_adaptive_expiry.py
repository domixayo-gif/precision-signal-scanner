"""Tests for the adaptive timeframe/expiry system: conditions, evidence gate, journal, replay, scanner wiring."""
import json, os, random, sys, tempfile, time, types, unittest
from unittest import mock

try:
    import iqoptionapi  # noqa
except ImportError:
    pkg = types.ModuleType("iqoptionapi"); sa = types.ModuleType("iqoptionapi.stable_api")
    sa.IQ_Option = type("IQ_Option", (), {}); const = types.ModuleType("iqoptionapi.constants")
    const.ACTIVES = {}
    sys.modules.update({"iqoptionapi": pkg, "iqoptionapi.stable_api": sa, "iqoptionapi.constants": const})
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())

import backtest, expiry_policy, market_conditions, trade_stats
from signal_journal import SignalJournal, shadow_result


def walk(n, seed, amp=0.00004, vol=0.00008, start=1700000040 - 1700000040 % 60):
    rnd, price, out = random.Random(seed), 1.1, []
    for k in range(n):
        o = price
        c = o + amp * ((k // 120) % 3 - 1) + rnd.gauss(0, vol)
        out.append({"from": start + 60 * k, "open": o, "close": c,
                    "high": max(o, c) + abs(rnd.gauss(0, vol / 2)), "low": min(o, c) - abs(rnd.gauss(0, vol / 2))})
        price = c
    return out


def candles_from_closes(closes, start=1700000040 - 1700000040 % 60, wick=0.00002):
    out, prev = [], closes[0]
    for k, c in enumerate(closes):
        out.append({"from": start + 60 * k, "open": prev, "close": c, "high": max(prev, c) + wick, "low": min(prev, c) - wick})
        prev = c
    return out


class ConditionTests(unittest.TestCase):
    def test_clean_trend_vs_noise(self):
        trend = candles_from_closes([1.1 + 0.0001 * i for i in range(60)])
        noise = candles_from_closes([1.1 + (0.0001 if i % 2 else -0.0001) for i in range(60)])
        t, n = market_conditions.describe_conditions(trend), market_conditions.describe_conditions(noise)
        self.assertGreater(t["efficiency"], 0.9); self.assertEqual(t["quality"], "clean")
        self.assertLess(n["efficiency"], 0.1); self.assertEqual(n["quality"], "choppy")

    def test_unavailable_when_history_is_short(self):
        self.assertEqual(market_conditions.describe_conditions(walk(20, 1)), {})
        self.assertEqual(market_conditions.describe_conditions(None), {})

    def test_conditions_ignore_everything_after_the_signal(self):
        data = walk(300, 2)
        before = market_conditions.describe_conditions(data[:200])
        after_change = data[:200] + [dict(c, close=c["close"] + 1.0, high=c["high"] + 1.0) for c in data[200:]]
        self.assertEqual(before, market_conditions.describe_conditions(after_change[:200]))

    def test_confidence_is_bounded_and_direction_aware(self):
        cond = market_conditions.describe_conditions(candles_from_closes([1.1 + 0.0001 * i for i in range(60)]))
        up, down = market_conditions.confidence_score(cond, "call"), market_conditions.confidence_score(cond, "put")
        self.assertTrue(0 <= down < up <= 1)


class StatsTests(unittest.TestCase):
    def test_summary_and_drawdown(self):
        s = trade_stats.summarize(["win", "win", "loss", "loss", "loss", "win", "draw"], 0.83)
        self.assertEqual((s["wins"], s["losses"], s["draws"]), (3, 3, 1))
        self.assertAlmostEqual(s["net"], round(3 * 0.83 - 3, 2))
        self.assertAlmostEqual(s["max_drawdown"], 3.0, places=2)   # equity peaks at +1.66, then three losses to -1.34
        self.assertAlmostEqual(trade_stats.breakeven_win_rate(0.83), 1 / 1.83)

    def test_wilson_interval_widens_with_few_samples(self):
        small, large = trade_stats.wilson_interval(6, 10), trade_stats.wilson_interval(600, 1000)
        self.assertGreater(small[1] - small[0], large[1] - large[0])


def obs(strategy, expiry, n, win_rate, regime="fast|clean", t0=0, seed=0):
    rnd = random.Random(seed + expiry)
    return [{"strategy": strategy, "ts": t0 + i * 60, "asset": "A", "regime": regime, "expiry": expiry,
             "result": "win" if rnd.random() < win_rate else "loss"} for i in range(n)]


class EvidenceGateTests(unittest.TestCase):
    def test_no_evidence_or_bad_evidence_keeps_default(self):
        for ev in (None, {}, {"schema": 2}):
            d = expiry_policy.decide_expiry("E", {"regime": "fast|clean"}, ev)
            self.assertEqual((d.expiry, d.avoid, d.source), (2, False, "default"))
        self.assertEqual(expiry_policy.decide_expiry("M", {}, None).expiry, 1)

    def test_stale_evidence_is_ignored(self):
        ev = {"schema": 1, "generated_ts": 1000, "strategies": {"E": {"selection": {"*": {"expiry": 3}}}}}
        self.assertEqual(expiry_policy.decide_expiry("E", {}, ev, now=1000 + 90 * 86400).expiry, 2)
        self.assertEqual(expiry_policy.decide_expiry("E", {}, ev, now=1000 + 86400).expiry, 3)

    def test_random_data_never_changes_expiry(self):
        rows = []
        for e in (2, 3, 5, 6):
            rows += obs("E", e, 600, 0.5, seed=1)
        ev = expiry_policy.build_evidence(rows)
        for choice in ev["strategies"]["E"]["selection"].values():
            self.assertEqual(choice.get("expiry", 2), 2)
            self.assertFalse(choice.get("avoid"))

    def test_real_edge_in_both_periods_is_selected(self):
        rows = obs("E", 2, 400, 0.50) + obs("E", 3, 400, 0.68) + obs("E", 5, 400, 0.50)
        ev = expiry_policy.build_evidence(rows)
        self.assertEqual(ev["strategies"]["E"]["selection"]["*"]["expiry"], 3)
        d = expiry_policy.decide_expiry("E", {"regime": "fast|clean"}, ev)
        self.assertEqual((d.expiry, d.source), (3, "evidence"))

    def test_edge_only_in_training_period_is_rejected_as_overfit(self):
        rows = obs("E", 2, 400, 0.50)
        good, bad = obs("E", 3, 240, 0.72), obs("E", 3, 160, 0.46, t0=240 * 60)   # 60/40 split by time
        ev = expiry_policy.build_evidence(rows + good + bad)
        self.assertEqual(ev["strategies"]["E"]["selection"]["*"]["expiry"], 2)

    def test_too_few_samples_is_rejected(self):
        rows = obs("E", 2, 60, 0.5) + obs("E", 3, 60, 0.9)
        ev = expiry_policy.build_evidence(rows)
        self.assertEqual(ev["strategies"]["E"]["selection"]["*"]["expiry"], 2)

    def test_six_minute_expiry_is_never_tradeable(self):
        rows = obs("E", 2, 400, 0.5) + obs("E", 6, 400, 0.8)
        ev = expiry_policy.build_evidence(rows)
        self.assertEqual(ev["strategies"]["E"]["selection"]["*"]["expiry"], 2)
        forged = {"schema": 1, "generated_ts": time.time(), "strategies": {"E": {"selection": {"*": {"expiry": 6}}}}}
        self.assertEqual(expiry_policy.decide_expiry("E", {}, forged).expiry, 2)

    def test_expiry_outside_the_strategys_tested_range_is_ignored(self):
        forged = {"schema": 1, "generated_ts": time.time(), "strategies": {"M": {"selection": {"*": {"expiry": 5}}}}}
        self.assertEqual(expiry_policy.decide_expiry("M", {}, forged).expiry, 1)

    def test_confidently_losing_regime_is_avoided_but_strategywide_is_not(self):
        rows = []
        for e in (2, 3, 5):
            rows += obs("E", e, 300, 0.40, regime="slow|choppy", seed=3)
            rows += obs("E", e, 300, 0.60, regime="fast|clean", seed=4)
        ev = expiry_policy.build_evidence(rows)
        sel = ev["strategies"]["E"]["selection"]
        self.assertTrue(sel["slow|choppy"].get("avoid"))
        self.assertFalse(sel["fast|clean"].get("avoid"))
        self.assertTrue(expiry_policy.decide_expiry("E", {"regime": "slow|choppy"}, ev).avoid)
        everything_bad = expiry_policy.build_evidence(sum((obs("E", e, 400, 0.35) for e in (2, 3, 5)), []))
        self.assertTrue(everything_bad["strategies"]["E"]["selection"]["*"].get("avoid"))
        self.assertFalse(expiry_policy.decide_expiry("E", {"regime": ""}, everything_bad).avoid)


class ReplayTests(unittest.TestCase):
    def test_five_minute_aggregation_drops_partial_buckets(self):
        data = candles_from_closes([1.1 + 0.0001 * i for i in range(13)], start=1700000100 // 300 * 300)
        five = backtest.aggregate_5m(data)
        self.assertEqual(len(five), 2)                       # 13 candles -> 2 complete buckets
        self.assertEqual(five[0]["open"], data[0]["open"]); self.assertEqual(five[0]["close"], data[4]["close"])

    def test_no_lookahead_prefix_replay_matches_full_replay(self):
        data = walk(700, 5)
        full = backtest.replay("M", "X", data)
        cut = 450
        prefix = backtest.replay("M", "X", data[:cut + 12])
        key = lambda s: (s["ts"], s["direction"])
        # a signal at candle i may use data[:i+1] only; the prefix must reproduce every signal that
        # (including its expiry outcome window) lies inside it
        inside = {key(s): s for s in full if s["ts"] < data[cut]["from"]}
        got = {key(s): s for s in prefix if s["ts"] < data[cut]["from"]}
        self.assertTrue(inside)
        self.assertEqual(set(inside), set(got))

    def test_future_data_cannot_change_a_past_signal(self):
        data = walk(700, 6)
        base = backtest.replay("M", "X", data, end_index=500)
        tampered = data[:501] + [dict(c, close=c["close"] * 1.5, open=c["open"] * 1.5, high=c["high"] * 1.5,
                                      low=c["low"] * 1.5) for c in data[501:]]
        again = backtest.replay("M", "X", tampered, end_index=500)
        self.assertEqual([(s["ts"], s["direction"], s["regime"]) for s in base],
                         [(s["ts"], s["direction"], s["regime"]) for s in again])

    def test_entry_is_next_open_and_exit_is_candle_at_broker_expiry(self):
        data = walk(400, 7)
        sigs = backtest.replay("M", "X", data, expiries=(1, 2))
        self.assertTrue(sigs)
        s = sigs[0]
        by_from = {c["from"]: c for c in data}
        close_ts = s["ts"] - backtest.ENTRY_DELAY
        entry = by_from[close_ts]["open"]
        from order_expiry import calculate_raw_expiry
        for minutes, shadow in s["shadow"].items():
            exit_price = by_from[calculate_raw_expiry(s["ts"], minutes) - 60]["close"]
            expected = "draw" if exit_price == entry else ("win" if (exit_price > entry) == (s["direction"] == "call") else "loss")
            self.assertEqual(shadow["result"], expected)

    def test_exposure_limits_same_asset_and_three_open(self):
        mk = lambda a, ts: {"asset": a, "ts": ts, "shadow": {2: {"result": "win", "end_ts": ts + 120}}}
        sigs = [mk("A", 0), mk("A", 30), mk("B", 31), mk("C", 32), mk("D", 33), mk("E", 125)]
        kept = [(s["asset"], s["ts"]) for s in backtest.apply_exposure(sigs, 2)]
        self.assertEqual(kept, [("A", 0), ("B", 31), ("C", 32), ("E", 125)])

    def test_simulator_has_no_built_in_edge_on_pure_noise(self):
        sigs = []
        for a in range(8):
            sigs += backtest.replay("M", f"A{a}", walk(2500, 100 + a, amp=0.0), expiries=(1, 2))
        rep = backtest.report(backtest.to_observations(sigs, expiries=(1, 2)))["M"]["expiries"]
        for e in ("1", "2"):
            self.assertAlmostEqual(rep[e]["all"]["win_rate"], 0.5, delta=0.04)

    def test_report_has_out_of_sample_split(self):
        sigs = backtest.replay("M", "X", walk(1500, 9), expiries=(1,))
        rep = backtest.report(backtest.to_observations(sigs, expiries=(1,)))["M"]["expiries"]["1"]
        self.assertIn("test_out_of_sample", rep)
        self.assertEqual(rep["train"]["n"] + rep["test_out_of_sample"]["n"], rep["all"]["n"])


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.path = os.path.join(self.dir, "j.json")
        self.now = 1700000100.0   # 20s past a minute boundary
        self.j = SignalJournal(self.path, clock=lambda: self.now)
        self.decision = expiry_policy.ExpiryDecision(2, "no evidence", False, "fast|clean")

    def record(self, **kw):
        sig = {"strategy": "E", "asset": "EURUSD", "direction": "call", "candle_time": 1700000040}
        sig.update(kw)
        return self.j.record_signal(sig, {"regime": "fast|clean"}, self.decision, 0.5, 100.0, "1m+5m", now=self.now)

    def test_shadow_outcomes_use_only_the_candle_at_expiry(self):
        jid = self.record()
        row = self.j.pending[jid]
        targets = {m: s["target_ts"] for m, s in row["shadow"].items()}
        # only candles that end BEFORE the 2-minute expiry exist: nothing resolves for 2m
        early = [{"from": t, "close": 99.0} for t in range(1700000040, targets["2"] - 60, 60)]
        self.j.observe("EURUSD", early, now=targets["2"] - 1)
        self.assertIsNone(self.j.pending[jid]["shadow"]["2"]["result"])
        done = early + [{"from": targets["2"] - 60, "close": 101.0}]
        self.j.observe("EURUSD", done, now=targets["2"] + 1)
        self.assertEqual(self.j.pending[jid]["shadow"]["2"]["result"], "win")

    def test_put_wins_when_price_falls_and_ties_are_draws(self):
        self.assertEqual(shadow_result("put", 100, 99), "win"); self.assertEqual(shadow_result("call", 100, 99), "loss")
        self.assertEqual(shadow_result("call", 100, 100), "draw")

    def test_missing_expiry_candle_becomes_unknown_and_signal_completes(self):
        jid = self.record()
        self.j.observe("EURUSD", [], now=self.now + 3600)
        self.assertNotIn(jid, self.j.pending)
        self.assertTrue(all(v == "unknown" for v in self.j.rows[-1]["shadow"].values()))
        self.assertEqual(self.j.observations(), [])

    def test_trade_link_outcome_and_persistence(self):
        jid = self.record()
        self.j.mark_traded(jid, 12345, 2, 1.0)
        self.j.record_trade_result(12345, "WIN", 0.83)
        for m, s in self.j.pending[jid]["shadow"].items():
            s["result"] = "win"
        self.j.expire_stale(now=self.now + 99999)
        row = self.j.rows[-1]
        self.assertEqual((row["trade"]["outcome"], row["trade"]["net"], row["expiry_chosen"], row["regime"]),
                         ("WIN", 0.83, 2, "fast|clean"))
        self.j.save()
        again = SignalJournal(self.path)
        self.assertEqual(again.rows[-1]["id"], row["id"])
        again.record_trade_result(12345, "LOSS", -1.0)       # order index restored from disk
        self.assertEqual(again.rows[-1]["trade"]["outcome"], "LOSS")
        with open(self.path) as fh:
            self.assertNotIn("password", fh.read().lower())

    def test_same_setup_seen_twice_is_one_signal_and_hourly_cap_applies(self):
        self.assertEqual(self.record(), self.record())
        j = SignalJournal(os.path.join(self.dir, "c.json"), max_per_hour=2)
        ids = [j.record_signal({"strategy": "M", "asset": f"A{i}", "direction": "call", "candle_time": i},
                               {}, self.decision, 0, 1.0, "1m", now=self.now) for i in range(4)]
        self.assertEqual([i is None for i in ids], [False, False, True, True])

    def test_merge_remote_keeps_ours_and_adds_missing(self):
        self.record(); self.j.expire_stale(now=self.now + 99999)
        mine = self.j.rows[-1]
        self.j.merge_remote({"rows": [mine, {"id": "old-1", "ts": 5, "strategy": "E", "asset": "A", "shadow": {"2": "win"}}]})
        self.assertEqual(sorted(r["id"] for r in self.j.rows), sorted([mine["id"], "old-1"]))


class ScannerWiringTests(unittest.TestCase):
    def setUp(self):
        import scanner
        self.scanner = scanner
        self.addCleanup(setattr, scanner, "EXPIRY_EVIDENCE", scanner.EXPIRY_EVIDENCE)

    def test_without_evidence_signal_keeps_strategy_expiry_and_is_journaled(self):
        sc = self.scanner; sc.EXPIRY_EVIDENCE = None
        sc.JOURNAL = SignalJournal(os.path.join(tempfile.mkdtemp(), "j.json"))
        data = walk(120, 1)
        sig = {"strategy": "E", "asset": "EURUSD", "direction": "call", "candle_time": data[-2]["from"], "expiry_minutes": 2}
        self.assertTrue(sc.annotate_signal(sig, "E", data[:-1], data[:30], data, "1m+5m"))
        self.assertEqual(sig["expiry_minutes"], 2)
        self.assertIn(sig["journal_id"], sc.JOURNAL.pending)
        self.assertEqual(sc.STAKE, 1.0)

    def test_evidence_can_change_expiry_and_can_block_a_regime(self):
        sc = self.scanner
        sc.JOURNAL = SignalJournal(os.path.join(tempfile.mkdtemp(), "j.json"))
        data = walk(120, 2)
        regime = market_conditions.describe_conditions(data[:-1])["regime"]
        sc.EXPIRY_EVIDENCE = {"schema": 1, "generated_ts": time.time(),
                              "strategies": {"E": {"selection": {regime: {"expiry": 3}}}}}
        sig = {"strategy": "E", "asset": "EURUSD", "direction": "call", "candle_time": 1, "expiry_minutes": 2}
        self.assertTrue(sc.annotate_signal(sig, "E", data[:-1], [], data, "1m+5m"))
        self.assertEqual(sig["expiry_minutes"], 3)
        sc.EXPIRY_EVIDENCE = {"schema": 1, "generated_ts": time.time(),
                              "strategies": {"E": {"selection": {regime: {"avoid": True}}}}}
        sig2 = {"strategy": "E", "asset": "EURUSD", "direction": "put", "candle_time": 2, "expiry_minutes": 2}
        self.assertFalse(sc.annotate_signal(sig2, "E", data[:-1], [], data, "1m+5m"))
        self.assertIn(sig2["journal_id"], sc.JOURNAL.pending)   # blocked signals are still measured

    def test_annotation_errors_never_block_or_change_a_trade(self):
        sc = self.scanner
        sig = {"strategy": "E", "asset": "X", "direction": "call", "candle_time": 3, "expiry_minutes": 2}
        with mock.patch.object(sc, "describe_conditions", side_effect=RuntimeError("boom")):
            self.assertTrue(sc.annotate_signal(sig, "E", [], [], [{"close": 1}], "1m"))
        self.assertEqual(sig["expiry_minutes"], 2)

    def test_default_expiries_match_scanner_settings(self):
        for key, minutes in expiry_policy.DEFAULT_EXPIRY.items():
            if self.scanner.STRATEGY_SETTINGS[key].get("order_target_minutes"):
                continue   # Strategy E fixes its own (longer) order duration; the evidence gate does not apply to it
            self.assertEqual(self.scanner.STRATEGY_SETTINGS[key]["expiry_minutes"], minutes)


class FetchHistoryTests(unittest.TestCase):
    class FakeClient:
        def __init__(self, total=2500, last=1700000000):
            self.rows = {last - 60 * i: {"from": last - 60 * i, "open": 1.0, "max": 1.1, "min": 0.9, "close": 1.05}
                         for i in range(total)}
            self.calls = []
        def get_candles(self, asset, interval, count, endtime):
            self.calls.append((asset, interval, count, endtime))
            ts = sorted(t for t in self.rows if t <= endtime)[-count:]
            return [self.rows[t] for t in ts]
        def buy(self, *a, **k): raise AssertionError("history download must never trade")
        buy_by_raw_expirations = buy

    def test_pages_backwards_dedupes_and_only_reads(self):
        import fetch_history
        client = self.FakeClient()
        out = fetch_history.download(client, "EURUSD-OTC", days=1, now=1700000000, sleep=0, page=500)
        starts = [c["from"] for c in out]
        self.assertEqual(starts, sorted(set(starts)))
        self.assertIn(len(out), (1440, 1441))
        self.assertGreaterEqual(starts[0], 1700000000 - 86400)
        self.assertEqual(starts[-1], 1700000000)
        self.assertGreaterEqual(len(client.calls), 3)
        self.assertTrue(all(call[1] == 60 for call in client.calls))

    def test_stops_when_the_broker_returns_nothing_new(self):
        import fetch_history
        client = self.FakeClient(total=10)
        out = fetch_history.download(client, "X", days=30, now=1700000000, sleep=0, page=1000)
        self.assertEqual(len(out), 10)

    def test_csv_roundtrips_into_the_backtester(self):
        import fetch_history
        data = [{"from": 1700000040 + 60 * i, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0} for i in range(5)]
        path = os.path.join(tempfile.mkdtemp(), "A.csv")
        fetch_history.write_csv(path, data)
        self.assertEqual(backtest.load_candles_csv(path), data)


class ScanPipelineTests(unittest.TestCase):
    def test_real_scan_journals_the_signal_keeps_expiry_and_resolves_shadows(self):
        import scanner as sc
        from test_scan_candle_counts import broker_like_candles
        sc.EXPIRY_EVIDENCE = None
        sc.JOURNAL = SignalJournal(os.path.join(tempfile.mkdtemp(), "j.json"))
        sc.ACTIVE_STRATEGY = "E"
        def fake_signal(asset, closed, secs, closed_5m):
            return {"asset": asset, "direction": "call", "candle_time": int(closed[-1]["from"]) + 60}, ""
        while not sc.SCAN_RESULTS_QUEUE.empty():
            sc.SCAN_RESULTS_QUEUE.get_nowait()
        with mock.patch.object(sc, "fetch_candles", broker_like_candles), \
             mock.patch.object(sc, "calculate_bb_signal", fake_signal), \
             mock.patch.object(sc, "get_asset_names", lambda: ["EURUSD"]), \
             mock.patch.object(sc, "ensure_connection", lambda: True), \
             mock.patch.object(sc, "REQUEST_PAUSE_SECONDS", 0), \
             mock.patch.object(sc.EMA_TRADE_HISTORY, "record_scan_summary", lambda **k: None):
            sc.IQ = object(); sc.ASSET_CURSOR = 0; sc.SCAN_IN_PROGRESS = True
            sc.scan_indicator_market(False, False, "E", sc.STRATEGY_GENERATION)
        result = sc.SCAN_RESULTS_QUEUE.get_nowait()["results"]
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["expiry_minutes"], 20)         # E fixes its own order duration; evidence never changes it
        self.assertIn(result[0]["journal_id"], sc.JOURNAL.pending)
        row = sc.JOURNAL.pending[result[0]["journal_id"]]
        self.assertEqual((row["strategy"], row["analysis_timeframe"], row["expiry_chosen"]), ("E", "1m+5m", 2))
        self.assertEqual(sc.STAKE, 1.0)


if __name__ == "__main__":
    unittest.main()
