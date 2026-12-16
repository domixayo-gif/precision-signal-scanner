"""Live-strategy learning: one change at a time, out-of-sample gates, forward test, promotion, automatic rollback,
verified consumption by the scanner, and strict refusal of anything touching risk, stake, account or authentication."""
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

from learning import live
from learning.ledger import Ledger
from learning.safety import SafetyViolation, validate_live_filters
from learned_filters import LearnedFilters

T0 = 1_790_000_000
GOOD, BAD = "fast|clean", "slow|choppy"


def make_rows(n, start_ts, seed, win_good=0.64, win_bad=0.36, strategy="M"):
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        ts = start_ts + i * 1800
        regime = BAD if rng.random() < 0.35 else GOOD
        win = rng.random() < (win_bad if regime == BAD else win_good)
        rows.append({"id": f"{strategy}-{seed}-{i}", "ts": ts, "strategy": strategy, "asset": rng.choice(["EURUSD", "GBPUSD", "AUDCAD"]),
                     "direction": "call", "regime": regime, "conditions": {"regime": regime}, "confidence": round(rng.uniform(0.2, 0.9), 3),
                     "shadow": {"1": "win" if win else "loss", "2": "win" if win else "loss"}})
    return rows


class SafetyWhitelistTests(unittest.TestCase):
    def test_only_restrictive_filters_are_accepted(self):
        ok = validate_live_filters({"blocked_regimes": ["a"], "blocked_hours_utc": [3, 4], "blocked_assets": ["EURUSD"], "min_confidence": 0.4})
        self.assertEqual(ok["min_confidence"], 0.4)
        for bad in ({"stake": 2}, {"daily_loss_limit": 50}, {"max_trades_per_day": 900}, {"martingale": True}, {"account_mode": "REAL"},
                    {"expiry": 5}, {"iq_password": "x"}, {"min_confidence": 0.95}, {"min_confidence": -1}, {"blocked_hours_utc": [25]},
                    {"blocked_hours_utc": list(range(9))}, {"blocked_assets": [str(i) for i in range(13)]}, {"anything_else": 1}):
            with self.assertRaises(SafetyViolation, msg=str(bad)):
                validate_live_filters(bad)

    def test_proposals_cannot_smuggle_protected_settings(self):
        d = tempfile.mkdtemp()
        json.dump([{"strategy": "M", "param": "stake", "value": 50}, {"strategy": "M", "param": "daily_loss_limit", "value": 999},
                   {"strategy": "M", "param": "min_confidence", "value": 0.99}], open(os.path.join(d, "p.json"), "w"))
        self.assertEqual(live.load_proposals(os.path.join(d, "p.json"), "M", live.full_filters()), [])


class CycleTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.rows = make_rows(500, T0, 1)

    def cycle(self, rows, now):
        return live.run_strategy(self.dir, "M", rows, now, resamples=300)

    def state(self):
        return live.LiveState(self.dir, "M").derive()

    def active(self):
        return json.load(open(os.path.join(self.dir, "live", "active_filters.json")))["strategies"]["M"]

    def test_full_lifecycle_validate_promote_rollback_with_audit_trail(self):
        now1 = self.rows[-1]["ts"] + 10
        r1 = self.cycle(self.rows, now1)
        validated = [e for e in r1["events"] if "backtest_validated" in e]
        self.assertEqual(len(validated), 1, r1)
        self.assertEqual(self.active()["status"], "genesis")                        # not yet deployed: forward test pending
        self.assertEqual(self.active()["filters"]["blocked_regimes"], [])
        # forward data after validation with the same dynamics -> promotion
        fwd = make_rows(300, now1 + 100, 2)
        now2 = fwd[-1]["ts"] + 10
        r2 = self.cycle(self.rows + fwd, now2)
        self.assertTrue(any("promoted" in e for e in r2["events"]), r2)
        a = self.active()
        self.assertEqual(a["status"], "promoted"); self.assertEqual(a["filters"]["blocked_regimes"], [BAD])
        self.assertEqual(a["filters"]["blocked_hours_utc"], []); self.assertEqual(a["filters"]["blocked_assets"], [])
        # the world changes: the blocked regime now wins and the kept regime loses -> automatic rollback
        flipped = make_rows(400, now2 + 100, 3, win_good=0.30, win_bad=0.75)
        now3 = flipped[-1]["ts"] + 10
        r3 = self.cycle(self.rows + fwd + flipped, now3)
        self.assertTrue(any("rolled_back" in e for e in r3["events"]), r3)
        self.assertEqual(self.active()["status"], "genesis")
        self.assertEqual(self.active()["filters"]["blocked_regimes"], [])
        st = self.state()
        self.assertEqual(st["versions"][st["baseline"]]["status"], "genesis")
        statuses = [v["status"] for v in st["versions"].values()]
        self.assertIn("rolled_back", statuses)
        ledger = Ledger(os.path.join(self.dir, "live", "M", "ledger.jsonl"))
        self.assertTrue(ledger.verify()[0])
        kinds = [r["type"] for r in ledger.records()]
        self.assertIn("live_experiment", kinds); self.assertIn("live_baseline", kinds)
        exp = [r["payload"] for r in ledger.records("live_experiment")][0]
        self.assertIn("gates", exp); self.assertIn("numbers", exp); self.assertEqual(exp["design"]["train_fraction"], 0.6)

    def test_only_one_change_per_candidate_and_no_second_experiment_while_one_is_pending(self):
        self.cycle(self.rows, self.rows[-1]["ts"] + 10)
        for v in self.state()["versions"].values():
            if v["parent"]:
                base = self.state()["versions"][v["parent"]]["params"]
                changed = [k for k in v["params"] if v["params"][k] != base[k]]
                self.assertEqual(len(changed), 1, changed)
        r = self.cycle(self.rows, self.rows[-1]["ts"] + 20)
        self.assertIn("waiting for the forward test", r.get("note", ""))

    def test_no_edge_no_change(self):
        rows = make_rows(500, T0, 5, win_good=0.5, win_bad=0.5)
        r = self.cycle(rows, rows[-1]["ts"] + 10)
        self.assertFalse([e for e in r["events"] if "backtest_validated" in e or "promoted" in e], r["events"])
        self.assertEqual(self.active()["status"], "genesis")

    def test_too_little_data_does_nothing(self):
        r = self.cycle(self.rows[:40], self.rows[39]["ts"] + 10)
        self.assertEqual(r["events"], []); self.assertIn("only", r["note"])

    def test_tampered_ledger_aborts_learning_for_that_strategy(self):
        self.cycle(self.rows, self.rows[-1]["ts"] + 10)
        p = os.path.join(self.dir, "live", "M", "ledger.jsonl")
        text = open(p).read().replace('"genesis"', '"promoted"', 1)
        open(p, "w").write(text)
        r = self.cycle(self.rows, self.rows[-1]["ts"] + 20)
        self.assertIn("integrity", r["aborted"])

    def test_learning_cannot_change_stake_expiry_or_limits(self):
        self.cycle(self.rows, self.rows[-1]["ts"] + 10)
        for v in self.state()["versions"].values():
            self.assertEqual(set(v["params"]), {"blocked_regimes", "blocked_hours_utc", "blocked_assets", "min_confidence"})


class ScannerConsumptionTests(unittest.TestCase):
    def good(self, **over):
        f = {"blocked_regimes": [BAD], "blocked_hours_utc": [3], "blocked_assets": ["EURJPY"], "min_confidence": 0.4}
        f.update(over)
        return {"schema": 1, "strategies": {"M": {"version": "LM-abc", "status": "promoted", "filters": f}}}

    def test_filters_block_only_what_they_name(self):
        lf = LearnedFilters(); lf.load_data(self.good())
        self.assertTrue(lf.check("M", "EURUSD", BAD, 10, 0.9)[0])
        self.assertTrue(lf.check("M", "EURJPY", GOOD, 10, 0.9)[0])
        self.assertTrue(lf.check("M", "EURUSD", GOOD, 3, 0.9)[0])
        self.assertTrue(lf.check("M", "EURUSD", GOOD, 10, 0.3)[0])
        self.assertFalse(lf.check("M", "EURUSD", GOOD, 10, 0.9)[0])
        self.assertFalse(lf.check("B", "EURUSD", BAD, 3, 0.0)[0])             # other strategies untouched

    def test_unpromoted_malformed_or_unsafe_entries_are_ignored(self):
        for data in ({"strategies": {"M": {"version": "x", "status": "backtest_validated", "filters": {}}}},
                     {"strategies": {"M": {"version": "x", "status": "promoted", "filters": {"stake": 5}}}},
                     {"strategies": {"M": {"version": "x", "status": "promoted", "filters": {"min_confidence": 5}}}},
                     {"strategies": {"E": {"version": "x", "status": "promoted", "filters": {}}}},
                     "garbage", None, {"strategies": []}):
            lf = LearnedFilters(); lf.load_data(data)
            self.assertEqual(lf.filters, {}, data)
            self.assertFalse(lf.check("M", "EURUSD", BAD, 3, 0.0)[0])

    def test_unreachable_store_keeps_the_strategy_as_coded(self):
        class Down:
            def load(self): raise RuntimeError("network down")
        lf = LearnedFilters(store=Down())
        self.assertFalse(lf.refresh()); self.assertTrue(lf.error)
        self.assertFalse(lf.check("M", "EURUSD", BAD, 3, 0.0)[0])

    def test_scanner_skips_a_blocked_signal_but_still_journals_it(self):
        import scanner as sc
        from signal_journal import SignalJournal
        sc.JOURNAL = SignalJournal(os.path.join(tempfile.mkdtemp(), "j.json"))
        sc.EXPIRY_EVIDENCE = None
        lf = LearnedFilters(); lf.load_data(self.good(blocked_regimes=[], blocked_hours_utc=[], blocked_assets=["EURUSD"], min_confidence=0.0))
        candles = [{"from": 1_790_000_000 + 60 * i, "open": 1.1, "close": 1.1001, "high": 1.1002, "low": 1.0999} for i in range(60)]
        sig = {"asset": "EURUSD", "direction": "call", "candle_time": candles[-1]["from"] + 60}
        with mock.patch.object(sc, "LEARNED", lf):
            self.assertFalse(sc.annotate_signal(sig, "M", candles, [], candles, "1m"))
            other = dict(sig, asset="GBPUSD")
            self.assertTrue(sc.annotate_signal(other, "M", candles, [], candles, "1m"))
        rows = list(sc.JOURNAL.pending.values())
        blocked = [r for r in rows if r["asset"] == "EURUSD"][0]
        self.assertEqual(blocked["learned_filter"], "LM-abc")
        self.assertEqual(len(rows), 2)                                           # evidence keeps flowing for rollback

    def test_scanner_never_imports_learning_beyond_the_validator(self):
        text = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "learned_filters.py"), encoding="utf-8").read()
        self.assertIn("from learning.safety import", text)
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith(("#", '"""')))
        for forbidden in ("ACCOUNT", "DAILY", "daily_pnl", "buy_by", "set_auto"):
            self.assertNotIn(forbidden, code, forbidden)


if __name__ == "__main__":
    unittest.main()
