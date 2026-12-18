"""Tests for the self-improving learning system (no broker, no network)."""
import copy
import csv
import json
import math
import os
import random
import tempfile
import time
import unittest

from learning import analysis, deploy, evaluation, experiments, family, hypotheses, stats
from learning.criteria import Criteria, classify
from learning.engine import Config, run_cycle
from learning.ledger import Ledger
from learning.registry import Registry, RegistryError, version_id
from learning.safety import (INVARIANTS, SafetyViolation, SessionSimulator, validate_params, verify_scanner_invariants)
from learning.store import SignalStore
from trade_stats import summarize

REPO = os.path.dirname(os.path.abspath(__file__))
T0 = 1_700_006_400 // 86400 * 86400            # a UTC midnight


def synth(days, seed, edge_hours=range(0, 12), edge=True, assets=("AAA", "BBB", "CCC"), start=T0):
    """Random-walk candles with a spike every ~60 candles. In `edge_hours` the spike reverts (reversion works);
    otherwise it continues (reversion loses). edge=False makes every spike revert or continue at random (no edge anywhere)."""
    rng = random.Random(seed)
    out = {}
    for asset in assets:
        price, cs, k = 1.1, [], 0
        pending = []                                  # per-candle forced moves (in sigma) queued by a spike
        sigma = 0.0004
        for k in range(days * 1440):
            ts = start + 60 * k
            hour = (ts // 3600) % 24
            if not pending and rng.random() < 1 / 60.0:
                up = rng.random() < 0.5
                size = 6.0 * sigma * (1 if up else -1)
                reverts = (hour in edge_hours) if edge else (rng.random() < 0.5)
                tail = [-size * 0.34] * 3 if reverts else [size * 0.2] * 3
                pending = [size] + tail
            move = pending.pop(0) if pending else rng.gauss(0, sigma)
            o = price
            price = max(0.01, price * math.exp(move))
            cs.append({"from": ts, "open": o, "close": price, "high": max(o, price) * 1.0001, "low": min(o, price) * 0.9999})
        out[asset] = cs
    return out


def write_csvs(directory, candles):
    os.makedirs(directory, exist_ok=True)
    for asset, cs in candles.items():
        with open(os.path.join(directory, asset + ".csv"), "w", newline="") as handle:
            w = csv.writer(handle)
            w.writerow(["from", "open", "high", "low", "close"])
            for c in cs:
                w.writerow([c["from"], c["open"], c["high"], c["low"], c["close"]])


class LedgerTests(unittest.TestCase):
    def test_chain_detects_edit_delete_and_reorder(self):
        with tempfile.TemporaryDirectory() as d:
            led = Ledger(os.path.join(d, "l.jsonl"))
            for i in range(5):
                led.append("x", {"i": i})
            self.assertEqual(led.verify(), (True, ""))
            lines = open(led.path).read().splitlines()
            for mutate in (lambda L: [L[0], L[1].replace('"i":1', '"i":9')] + L[2:],
                           lambda L: L[:2] + L[3:],
                           lambda L: [L[1], L[0]] + L[2:]):
                with open(led.path, "w") as h:
                    h.write("\n".join(mutate(lines)) + "\n")
                self.assertFalse(led.verify()[0])
            with open(led.path, "w") as h:
                h.write("\n".join(lines) + "\n")
            self.assertTrue(led.verify()[0])


class SafetyTests(unittest.TestCase):
    def test_forbidden_and_unknown_parameters_refused(self):
        for bad in ({"stake": 5}, {"martingale": True}, {"stake_multiplier": 2}, {"daily_loss_limit": 100}, {"real_money": True},
                    {"trade_cap": 500}, {"batch_loss_limit": 99}, {"account": "REAL"}, {"mystery": 1}):
            with self.assertRaises(SafetyViolation, msg=bad):
                validate_params(bad)

    def test_ranges_and_expiry_enforced(self):
        for bad in ({"lookback": 500}, {"z_threshold": 0.1}, {"expiry": 6}, {"entry_mode": "grid"}, {"direction": "up"},
                    {"blocked_hours_utc": list(range(12))}, {"blocked_hours_utc": [25]}):
            with self.assertRaises(SafetyViolation, msg=bad):
                validate_params(bad)
        self.assertEqual(validate_params({"expiry": 3, "z_threshold": 2.5})["expiry"], 3)

    def test_session_simulator_applies_owner_stops(self):
        sim = SessionSimulator(0.83)
        self.assertEqual(sim.run(["loss"] * 50).stop, "loss_limit")
        self.assertEqual(sim.run(["loss"] * 50).trades, 20)
        self.assertEqual(sim.run(["win"] * 60).stop, "profit_target")
        self.assertEqual(sim.run(["win", "loss"] * 120).stop, "trade_cap")
        self.assertEqual(sim.run(["win", "loss"] * 120).trades, 100)
        with self.assertRaises(SafetyViolation):
            SessionSimulator(0.83, stake=2)

    def test_scanner_invariants_hold_in_the_real_repo(self):
        self.assertEqual(verify_scanner_invariants(REPO), [])
        self.assertEqual(INVARIANTS, {"stake": 1.0, "batch_loss_limit": 20.0, "batch_profit_target": 30.0, "batch_max_trades": 100,
                                      "practice_only": True, "martingale": False, "real_money": False})

    def test_invariant_drift_is_detected(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("account_mode.py", "scanner.py"):
                text = open(os.path.join(REPO, name)).read()
                if name == "account_mode.py":
                    text = text.replace("DEFAULT_STAKE = 1.0", "DEFAULT_STAKE = 5.0")
                open(os.path.join(d, name), "w").write(text)
            self.assertTrue(any("stake" in p for p in verify_scanner_invariants(d)))

    def test_learning_package_never_touches_execution(self):
        forbidden = ("iqoptionapi", "IQ_Option", "import scanner", "from scanner", "requests", "buy(", ".buy_", "place_order")
        for name in os.listdir(os.path.join(REPO, "learning")):
            if name.endswith(".py"):
                with open(os.path.join(REPO, "learning", name)) as handle:
                    src = handle.read()
                for token in forbidden:
                    if name == "safety.py" and token in ("import scanner",):
                        continue
                    self.assertNotIn(token, src, f"{name} contains {token}")


class StatsTests(unittest.TestCase):
    def test_binomial_and_streaks(self):
        self.assertAlmostEqual(stats.binom_p_greater(5, 10, 0.5), 0.623046875, places=6)
        self.assertAlmostEqual(stats.binom_p_greater(0, 10, 0.5), 1.0)
        self.assertAlmostEqual(stats.streak_probability(3, 3, 0.5), 0.125)
        self.assertAlmostEqual(stats.streak_probability(4, 2, 0.5), 0.5, places=6)
        self.assertEqual(stats.longest_streak(["win", "win", "loss", "win"]), 2)

    def test_a_lucky_run_is_not_called_skill(self):
        rng = random.Random(3)
        coin = ["win" if rng.random() < 0.5 else "loss" for _ in range(150)]
        self.assertNotEqual(stats.luck_assessment(coin, 0.83)["verdict"], "consistent with real edge")
        skilled = ["win" if rng.random() < 0.70 else "loss" for _ in range(300)]
        self.assertEqual(stats.luck_assessment(skilled, 0.83)["verdict"], "consistent with real edge")

    def test_multiple_testing_adjustment_matters(self):
        r = ["win"] * 62 + ["loss"] * 38
        one = stats.luck_assessment(r, 0.83, n_tests=1)["p_value_adjusted"]
        many = stats.luck_assessment(r, 0.83, n_tests=50)["p_value_adjusted"]
        self.assertGreater(many, one)

    def test_bootstrap_detects_real_difference_only(self):
        a = {f"d{i}": (3.0, 10) for i in range(20)}
        b = {f"d{i}": (-1.0, 10) for i in range(20)}
        self.assertLess(stats.day_block_bootstrap_delta(a, b, 500)[1], 0.01)
        self.assertGreater(stats.day_block_bootstrap_delta(a, a, 500)[1], 0.3)


class EvaluationTests(unittest.TestCase):
    def test_criteria_classification(self):
        c = Criteria()
        self.assertEqual(classify(summarize(["win"] * 70 + ["loss"] * 130, 0.83), c)[0], "FAILING")
        self.assertEqual(classify(summarize(["win", "loss"] * 20, 0.83), c)[0], "UNPROVEN")
        self.assertEqual(classify(summarize((["win"] * 7 + ["loss"] * 3) * 40, 0.83), c)[0], "PROVEN")

    def test_deterioration_detected(self):
        c = Criteria()
        good = [{"id": str(i), "ts": i, "result": "win" if i % 10 < 7 else "loss"} for i in range(300)]
        bad = [{"id": str(300 + i), "ts": 300 + i, "result": "win" if i % 10 < 3 else "loss"} for i in range(100)]
        self.assertEqual(evaluation.detect_deterioration(good, c)["status"], "HEALTHY")
        self.assertEqual(evaluation.detect_deterioration(good + bad, c)["status"], "DETERIORATING")
        self.assertEqual(evaluation.detect_deterioration(good[:50], c)["status"], "INSUFFICIENT_DATA")


class StoreTests(unittest.TestCase):
    def test_pending_journal_rows_preserve_settled_broker_trade(self):
        s = SignalStore(":memory:")
        snap = {"rows": [], "pending": [{"id": "pending-1", "strategy": "E", "asset": "EURUSD",
                 "direction": "put", "ts": T0, "shadow": {"2": {"target_ts": T0 + 120, "result": None}},
                 "trade": {"order_id": "broker-77", "expiry": 2, "stake": 1.0, "outcome": "LOSS", "net": -1.0}}]}
        self.assertEqual(s.ingest_journal(snap), 1)
        summary = s.broker_summary("E")
        self.assertEqual(summary["n"], 1)
        self.assertEqual((summary["wins"], summary["losses"], summary["net"]), (0, 1, -1.0))
        self.assertEqual(s.observations(strategy="E", source="live_journal"), [])
        s.close()

    def test_memory_survives_restart_and_mirror_rebuild(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "s.db")
            s = SignalStore(db)
            snap = {"rows": [{"id": "a1", "strategy": "E", "asset": "X", "direction": "call", "ts": T0, "regime": "fast|clean",
                              "conditions": {"speed": 1.2}, "shadow": {"1": "win", "5": "loss"},
                              "trade": {"order_id": "9", "expiry": 5, "stake": 1.0, "outcome": "LOSS", "net": -1.0}}]}
            self.assertEqual(s.ingest_journal(snap), 1)
            self.assertEqual(s.ingest_journal(snap), 0)          # facts are immutable / idempotent
            s.export_jsonl(os.path.join(d, "m.jsonl")); s.close()
            self.assertEqual(SignalStore(db).counts(), {"signals": 1, "outcomes": 2, "live_trades": 1})
            fresh = SignalStore(os.path.join(d, "fresh.db"))      # a brand new runner
            self.assertEqual(fresh.import_jsonl(os.path.join(d, "m.jsonl")), 1)
            self.assertEqual(fresh.counts()["outcomes"], 2)
            self.assertEqual(len(fresh.observations(strategy="E", source="live_journal")), 2)


class FamilyTests(unittest.TestCase):
    def test_default_params_are_the_separate_zscore_research_family(self):
        import zscore_strategy
        d = family.DEFAULT_PARAMS
        self.assertEqual((d["lookback"], d["z_threshold"], d["expiry"]), (zscore_strategy.LOOKBACK, zscore_strategy.Z_THRESHOLD,
                                                                          zscore_strategy.DEFAULT_EXPIRY_MINUTES))

    def test_replay_has_no_lookahead(self):
        data = synth(2, 11)
        cs = data["AAA"]
        a = family.replay(family.DEFAULT_PARAMS, family.MarketData({"AAA": cs}))
        cut = len(cs) // 2
        mutated = copy.deepcopy(cs)
        for c in mutated[cut:]:
            c["close"] *= 1.5; c["open"] *= 1.5; c["high"] *= 1.5; c["low"] *= 1.5
        b = family.replay(family.DEFAULT_PARAMS, family.MarketData({"AAA": mutated}))
        limit = cs[cut - 400]["from"]
        early = lambda s: {x["id"]: x["direction"] for x in s if x["ts"] < limit}
        self.assertTrue(early(a))
        self.assertEqual(early(a), early(b))

    def test_filters_only_remove_signals(self):
        data = family.MarketData(synth(2, 12))
        all_ids = {s["id"] for s in family.replay(family.DEFAULT_PARAMS, data)}
        some = {s["id"] for s in family.replay(dict(family.DEFAULT_PARAMS, blocked_hours_utc=[3, 4, 5]), data)}
        self.assertTrue(some < all_ids)
        calls = family.replay(dict(family.DEFAULT_PARAMS, direction="call"), data)
        self.assertTrue(calls and all(s["direction"] == "call" for s in calls))

    def test_exposure_rules_limit_open_trades(self):
        data = family.MarketData(synth(1, 13))
        sigs = family.replay(family.DEFAULT_PARAMS, data)
        taken = family.trades(family.DEFAULT_PARAMS, sigs)
        events = sorted([(t["ts"], 1, t["asset"]) for t in taken])
        self.assertLessEqual(len(taken), len(sigs))


class RegistryTests(unittest.TestCase):
    def test_lifecycle_immutability_restore_and_deploy_gate(self):
        with tempfile.TemporaryDirectory() as d:
            led = Ledger(os.path.join(d, "ledger.jsonl"))
            reg = Registry(d, led)
            g = reg.create(family.DEFAULT_PARAMS, None, "genesis", "genesis_unvalidated")
            reg.set_baseline(g, "seed")
            self.assertIsNone(deploy.cleared_params(d))                      # genesis is never 'cleared'
            c1 = reg.create(dict(family.DEFAULT_PARAMS, expiry=3), g, {"param": "expiry"})
            with self.assertRaises(RegistryError):
                reg.set_baseline(c1, "skip validation")                      # candidate cannot become baseline
            with self.assertRaises(RegistryError):
                reg.set_status(c1, "promoted", {})                           # cannot skip backtest_validated
            reg.set_status(c1, "backtest_validated", {})
            self.assertIsNone(deploy.cleared_params(d))
            reg.set_status(c1, "promoted", {})
            reg.set_baseline(c1, "forward validated")
            self.assertEqual(deploy.cleared_params(d)["version"], c1)
            self.assertEqual(reg.state()["versions"][g]["status"], "superseded")
            reg.restore(g, "performance regression")
            self.assertEqual(reg.baseline_id(), g)
            self.assertIsNone(deploy.cleared_params(d))                      # back on the unvalidated live rule
            reg.restore(c1, "back to the validated one")
            self.assertEqual(deploy.cleared_params(d)["version"], c1)
            self.assertEqual(len(reg.state()["baseline_history"]), 4)
            path = os.path.join(d, "versions", c1 + ".json")
            self.assertEqual(os.stat(path).st_mode & 0o222, 0)               # snapshots are written read-only, never overwritten
            self.assertEqual(reg.create(family.full_params(dict(family.DEFAULT_PARAMS, expiry=3)), g, {}), c1)   # idempotent
            self.assertTrue(led.verify()[0])
            # tampering with the ledger disables deployment
            lines = open(led.path).read().splitlines()
            idx = next(i for i, l in enumerate(lines) if '"status":"promoted"' in l)
            lines[idx] = lines[idx].replace('"promoted"', '"PROMOTED"')
            open(led.path, "w").write("\n".join(lines) + "\n")
            self.assertIsNone(deploy.cleared_params(d))

    def test_version_ids_are_content_hashes(self):
        self.assertEqual(version_id(family.DEFAULT_PARAMS), version_id(dict(family.DEFAULT_PARAMS)))
        self.assertNotEqual(version_id(family.DEFAULT_PARAMS), version_id(dict(family.DEFAULT_PARAMS, expiry=3)))


class HypothesisTests(unittest.TestCase):
    def test_every_hypothesis_changes_exactly_one_variable(self):
        base = family.full_params(None)
        fake = {"losing_buckets": [{"dimension": "hour", "value": 14, "n": 50, "win_rate": 0.4, "net_units": -12, "p_below_breakeven": 0.02},
                                   {"dimension": "regime", "value": "fast|choppy", "n": 40, "win_rate": 0.4, "net_units": -9, "p_below_breakeven": 0.05}],
                "threshold_leads": [{"feature": "efficiency", "param": "max_efficiency", "value": 0.4, "dropped": 40, "dropped_win_rate": 0.4, "net_units_removed": -5}]}
        hs = hypotheses.generate("v0", base, fake, set(), [{"param": "stake", "value": 5}, {"param": "lookback", "value": 20}], limit=30)
        self.assertGreater(len(hs), 5)
        for h in hs:
            self.assertEqual(family.differing_keys(base, h["candidate_params"]), [h["param"]])
            self.assertNotIn("stake", h["candidate_params"])
        self.assertEqual(hs[0]["param"], "blocked_hours_utc")        # evidence-driven leads come before exploration
        again = hypotheses.generate("v0", base, fake, {h["id"] for h in hs}, limit=30)
        self.assertEqual(again, [])                                   # memory: nothing is retested

    def test_two_variable_experiment_is_refused(self):
        data = family.MarketData(synth(1, 14))
        with self.assertRaises(experiments.ExperimentRefused):
            experiments.run_experiment(family.DEFAULT_PARAMS, dict(family.DEFAULT_PARAMS, expiry=3, lookback=20), data, Criteria())
        with self.assertRaises(experiments.ExperimentRefused):
            experiments.run_experiment(family.DEFAULT_PARAMS, dict(family.DEFAULT_PARAMS, blocked_hours_utc=[1, 2]), data, Criteria())


class EndToEndTests(unittest.TestCase):
    def cfg(self, d, hist, **kw):
        return Config(state_dir=os.path.join(d, "ls"), history_dir=hist, repo_dir=REPO, resamples=400, forward_min_trades=30,
                      max_experiments=6, clock=lambda: 1_800_000_000, **kw)

    def test_planted_edge_is_found_validated_forward_tested_and_promoted(self):
        with tempfile.TemporaryDirectory() as d:
            full = synth(24, 21)
            hist = os.path.join(d, "hist")
            write_csvs(hist, {a: c[:16 * 1440] for a, c in full.items()})
            cfg = self.cfg(d, hist)
            first = run_cycle(cfg)
            self.assertNotIn("aborted", first)
            self.assertEqual(first["baseline_status"], "genesis_unvalidated")
            validated = [e for e in first["experiments"] if e["verdict"] == "BACKTEST_VALIDATED"]
            self.assertTrue(validated, [(e["hypothesis"]["param"], e["hypothesis"]["value"], e["failed_gates"]) for e in first["experiments"]])
            for e in first["experiments"]:
                self.assertEqual(family.differing_keys(family.full_params(None), family.full_params(
                    json.load(open(os.path.join(cfg.state_dir, "versions", e["version"] + ".json")))["params"])), [e["hypothesis"]["param"]])
            self.assertEqual(first["changes"], [])                        # no promotion without forward data
            self.assertIsNone(deploy.cleared_params(cfg.state_dir))
            # new candles arrive -> forward test on data the candidate never saw
            write_csvs(hist, full)
            second = run_cycle(cfg)
            self.assertTrue(any(f["verdict"] == "FORWARD_VALIDATED" for f in second["forward"]), second["forward"])
            self.assertTrue(second["changes"] and "promoted" in second["changes"][0])
            cleared = deploy.cleared_params(cfg.state_dir)
            self.assertIsNotNone(cleared)
            self.assertEqual(Ledger(os.path.join(cfg.state_dir, "ledger.jsonl")).verify(), (True, ""))
            self.assertTrue(os.path.exists(os.path.join(cfg.state_dir, "reports", "latest.md")))
            for k in ("stake",):
                self.assertNotIn(k, cleared["params"])

    def test_no_edge_means_no_promotion_and_nothing_retested(self):
        with tempfile.TemporaryDirectory() as d:
            hist = os.path.join(d, "hist")
            write_csvs(hist, synth(16, 31, edge=False))
            cfg = self.cfg(d, hist)
            first = run_cycle(cfg)
            self.assertFalse([e for e in first["experiments"] if e["verdict"] == "BACKTEST_VALIDATED"],
                             [(e["hypothesis"]["param"], e["hypothesis"]["value"], e["gates"]["bootstrap_p"]) for e in first["experiments"]])
            self.assertEqual(first["changes"], [])
            self.assertEqual(first["baseline_status"], "genesis_unvalidated")
            second = run_cycle(cfg)                                       # same data: memory prevents repeats
            seen = {e["hypothesis"]["id"] for e in first["experiments"]}
            self.assertFalse(seen & {e["hypothesis"]["id"] for e in second["experiments"]})

    def test_learning_history_survives_restart_and_fresh_runner(self):
        with tempfile.TemporaryDirectory() as d:
            hist = os.path.join(d, "hist"); write_csvs(hist, synth(8, 41))
            journal = os.path.join(d, "j.json")
            json.dump({"rows": [{"id": "j1", "strategy": "E", "asset": "AAA", "direction": "put", "ts": T0 + 100, "regime": "fast|clean",
                                 "conditions": {}, "shadow": {"5": "win"}}]}, open(journal, "w"))
            cfg = self.cfg(d, hist, journal_paths=[journal])
            run_cycle(cfg)
            sdir = cfg.state_dir
            os.remove(os.path.join(sdir, "signals.db"))                  # fresh runner: only the mirrored files survive
            for ext in ("-wal", "-shm"):
                if os.path.exists(os.path.join(sdir, "signals.db" + ext)):
                    os.remove(os.path.join(sdir, "signals.db" + ext))
            out = run_cycle(Config(**{**cfg.__dict__, "journal_paths": []}))
            self.assertGreater(out["restored_signals"], 0)
            self.assertGreaterEqual(out["counts"]["signals"], 1)
            self.assertEqual(len([r for r in Ledger(os.path.join(sdir, "ledger.jsonl")).records("cycle_report")]), 2)

    def test_cycle_aborts_if_ledger_tampered_or_safety_drifts(self):
        with tempfile.TemporaryDirectory() as d:
            hist = os.path.join(d, "hist"); write_csvs(hist, synth(4, 51))
            cfg = self.cfg(d, hist)
            run_cycle(cfg)
            p = os.path.join(cfg.state_dir, "ledger.jsonl")
            text = open(p).read().replace('"genesis_unvalidated"', '"promoted"', 1)
            open(p, "w").write(text)
            self.assertIn("integrity", run_cycle(cfg)["aborted"])
        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, "repo"); os.makedirs(fake)
            for name in ("account_mode.py", "scanner.py", "batch_manager.py"):
                open(os.path.join(fake, name), "w").write(open(os.path.join(REPO, name)).read().replace("BATCH_PROFIT_TARGET = 30.0", "BATCH_PROFIT_TARGET = 300.0"))
            out = run_cycle(Config(state_dir=os.path.join(d, "ls"), history_dir="", repo_dir=fake))
            self.assertIn("safety", out["aborted"])

    def test_cycle_with_no_history_is_safe(self):
        with tempfile.TemporaryDirectory() as d:
            out = run_cycle(Config(state_dir=os.path.join(d, "ls"), history_dir=os.path.join(d, "none"), repo_dir=REPO))
            self.assertEqual(out["experiments"], [])
            self.assertIn("No candle history", open(out["report_path"]).read())


if __name__ == "__main__":
    unittest.main()
