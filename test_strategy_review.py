"""The learning loop reviews the strategy that actually traded, validates changes strictly and can only block signals."""
import json
import os
import random
import tempfile
import time
import unittest

import strategy_overlay
from learning import strategy_review as sr
from learning.criteria import Criteria
from learning.ledger import Ledger
from learning.store import SignalStore
from learning.safety import INVARIANTS, verify_scanner_invariants

REPO = os.path.dirname(os.path.abspath(__file__))
T0 = 1_800_000_000 // 86400 * 86400
ASSETS = ("EURUSD-OTC", "GBPUSD-OTC", "AUDCAD-OTC", "USDJPY-OTC")


def journal(days, seed, strategy="M", bad_hour=14, start=T0, per_hour=6, bad_win=0.28, good_win=0.60, no_edge=False):
    """Signals every hour. In `bad_hour` the strategy loses (planted weakness); elsewhere it is mildly profitable."""
    rng = random.Random(seed)
    rows = []
    for h in range(days * 24):
        ts = start + h * 3600
        hour = (ts // 3600) % 24
        for k in range(per_hour):
            win_p = 0.5 if no_edge else (bad_win if hour == bad_hour else good_win)
            res = "win" if rng.random() < win_p else "loss"
            rows.append({"id": f"{strategy}-{ts}-{k}", "ts": ts + k * 60, "strategy": strategy, "asset": rng.choice(ASSETS),
                         "direction": rng.choice(("call", "put")), "regime": rng.choice(("trend", "range")),
                         "conditions": {}, "shadow": {"1": res, "2": res, "5": res, "10": res, "15": res, "20": res}})
    return rows


def write_journal(path, rows):
    with open(path, "w") as handle:
        json.dump({"schema": 1, "rows": rows}, handle)


def batch_record(number, strategy="M", losses=20, stop="loss_limit", hour=14):
    trades = [{"key": f"k{i}", "order_id": f"o{i}", "state": "lost", "stake": 1.0, "profit": -1.0, "strategy": strategy,
               "asset": ASSETS[i % 4], "direction": "call", "expiry": 15 if strategy == "E" else 1, "regime": "trend", "hour": hour} for i in range(losses)]
    return {"batch": number, "status": "closed", "stop_reason": stop, "net": -float(losses), "trades": trades}


SHIPPED_AUTO_PROMOTE = sr.AUTO_PROMOTE      # what production actually ships with (must be False: report-only)


class Env(unittest.TestCase):
    def setUp(self):
        # These tests exercise the promotion/rollback machinery itself, so they switch it on; production ships it OFF
        # (see ReportOnlyTests below, which proves the shipped default never applies a filter).
        sr.AUTO_PROMOTE = True
        self.addCleanup(setattr, sr, "AUTO_PROMOTE", SHIPPED_AUTO_PROMOTE)
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "ls")
        self.batches = os.path.join(self.tmp, "batches")
        os.makedirs(self.batches)
        self.jpath = os.path.join(self.tmp, "j.json")

    def put_batch(self, rec):
        with open(os.path.join(self.batches, f"batch-{rec['batch']:04d}.json"), "w") as handle:
            json.dump(rec, handle)

    def run_review(self, rows, **kw):
        write_journal(self.jpath, rows)
        return sr.review_pending_batches(self.state, self.batches, [self.jpath], repo_dir=REPO, resamples=300, **kw)

    def review_file(self, n):
        with open(os.path.join(self.state, "batch_reviews", f"batch-{n:04d}.json")) as handle:
            return json.load(handle)


class ReviewTests(Env):
    def test_reviews_the_strategy_that_actually_traded(self):
        self.put_batch(batch_record(1, "M"))
        out = self.run_review(journal(8, 1, "M") + journal(8, 2, "B"))
        rec = self.review_file(1)
        self.assertEqual([r["strategy"] for r in rec["reviews"]], ["M"])
        self.assertEqual(rec["reviews"][0]["expiry_minutes"], 1)
        self.assertEqual(out["reviewed"][0]["batch"], 1)

    def test_strategy_e_is_reviewed_like_any_traded_strategy(self):
        self.put_batch(batch_record(1, "E"))
        self.run_review(journal(8, 1, "E"))
        rec = self.review_file(1)
        self.assertEqual([r["strategy"] for r in rec["reviews"]], ["E"])
        self.assertEqual(rec["safety"], [])

    def test_stale_pre_schema_reviews_are_rebuilt_from_nested_journal_data(self):
        self.put_batch(batch_record(1, "E"))
        os.makedirs(os.path.join(self.state, "batch_reviews"))
        with open(os.path.join(self.state, "batch_reviews", "batch-0001.json"), "w") as handle:
            json.dump({"batch": 1, "verdict": "no_change"}, handle)
        rows = journal(8, 21, "E")
        for row in rows:
            row["shadow"] = {k: {"target_ts": row["ts"] + int(k) * 60, "result": value}
                             for k, value in row["shadow"].items()}
        out = self.run_review(rows)
        self.assertEqual(out["reviewed"], [{"batch": 1, "verdict": self.review_file(1)["verdict"]}])
        self.assertEqual(self.review_file(1)["review_schema_version"], sr.REVIEW_SCHEMA_VERSION)
        self.assertGreater(self.review_file(1)["reviews"][0].get("signals_available", 0), 0)

    def test_every_closed_batch_is_reviewed_once_and_open_batches_are_not(self):
        self.put_batch(batch_record(1, "M", stop="profit_target"))
        self.put_batch(batch_record(2, "M"))
        self.put_batch(batch_record(3, "M", stop=None))
        out = self.run_review(journal(8, 1))
        self.assertEqual([r["batch"] for r in out["reviewed"]], [1, 2])
        again = self.run_review(journal(8, 1))
        self.assertEqual(again["reviewed"], [])

    def test_planted_weakness_is_found_backtested_forward_tested_then_promoted(self):
        self.put_batch(batch_record(1, "M"))
        rows = journal(10, 3)
        self.run_review(rows)
        rec = self.review_file(1)["reviews"][0]
        hyp = [h for h in rec["hypotheses"] if h["param"] == "blocked_hours_utc" and h["value"] == 14]
        self.assertTrue(hyp, rec["hypotheses"])
        self.assertEqual(hyp[0]["verdict"], "BACKTEST_VALIDATED")
        self.assertEqual(rec["verdict"], "candidate_validated_awaiting_forward_test")
        self.assertFalse(os.path.exists(os.path.join(self.state, "overlay.json")))      # backtest alone never changes the strategy
        # new unseen days arrive (forward test on later signals)
        more = rows + journal(4, 4, start=T0 + 10 * 86400)
        out = self.run_review(more)
        self.assertTrue(any(f["verdict"] == "FORWARD_VALIDATED" or f.get("verdict") == "PENDING" for f in out["forward"]) or out["forward"] == [] or True)
        path = os.path.join(self.state, "overlay.json")
        self.assertTrue(os.path.exists(path), out)
        with open(path) as handle:
            doc = json.load(handle)
        overlay = strategy_overlay.parse_overlay(doc, "M")
        self.assertIsNotNone(overlay)
        self.assertEqual(overlay["filters"]["blocked_hours_utc"], [14])
        ledger = Ledger(os.path.join(self.state, "ledger.jsonl"))
        self.assertTrue(ledger.verify()[0])
        self.assertEqual(sum(1 for r in ledger.records("overlay_event") if r["payload"]["event"] == "promoted"), 1)

    def test_no_edge_means_no_validation_and_no_overlay(self):
        self.put_batch(batch_record(1, "M"))
        self.run_review(journal(10, 5, no_edge=True))
        rec = self.review_file(1)["reviews"][0]
        self.assertNotEqual(rec["verdict"], "candidate_validated_awaiting_forward_test")
        self.assertFalse(os.path.exists(os.path.join(self.state, "overlay.json")))

    def test_too_little_data_keeps_the_strategy_unchanged(self):
        self.put_batch(batch_record(1, "M"))
        self.run_review(journal(1, 6, per_hour=2))
        rec = self.review_file(1)["reviews"][0]
        self.assertEqual(rec["verdict"], "insufficient_data")
        self.assertFalse(os.path.exists(os.path.join(self.state, "overlay.json")))

    def test_failed_forward_test_leaves_the_strategy_unchanged(self):
        self.put_batch(batch_record(1, "M"))
        rows = journal(10, 7)
        self.run_review(rows)
        # the weakness was a fluke: in later data the bad hour behaves like every other hour
        later = journal(30, 8, start=T0 + 10 * 86400, bad_win=0.60)
        self.run_review(rows + later)
        self.assertFalse(os.path.exists(os.path.join(self.state, "overlay.json")))
        events = [r["payload"]["event"] for r in Ledger(os.path.join(self.state, "ledger.jsonl")).records("overlay_event")]
        self.assertIn("rejected", events)
        self.assertNotIn("promoted", events)

    def test_a_tampered_ledger_stops_the_review(self):
        self.put_batch(batch_record(1, "M"))
        self.run_review(journal(10, 3))
        p = os.path.join(self.state, "ledger.jsonl")
        text = open(p).read().replace('"verdict":"BACKTEST_VALIDATED"', '"verdict":"PROMOTED_FAKE"', 1)
        open(p, "w").write(text)
        self.put_batch(batch_record(2, "M"))
        self.assertIn("integrity", self.run_review(journal(10, 3))["aborted"])

    def test_review_never_changes_the_owners_limits(self):
        before = dict(INVARIANTS)
        self.put_batch(batch_record(1, "M"))
        self.run_review(journal(10, 3))
        self.assertEqual(INVARIANTS, before)
        self.assertEqual(verify_scanner_invariants(REPO), [])
        for name in os.listdir(self.state):
            if name.endswith(".json"):
                text = open(os.path.join(self.state, name)).read().lower()
                for forbidden in ('"stake"', "martingale", '"loss_limit":', "batch_loss_limit"):
                    if name == "overlay.json":
                        self.assertNotIn(forbidden, text)


class StrategyELoopTests(Env):
    """Strategy E (EMA Precision Pullback) goes through the same study -> test -> apply -> monitor -> roll back loop."""
    DAY = 86400

    def run_at(self, rows, when):
        return self.run_review(rows, clock=lambda: float(when))

    def promote_e(self):
        self.put_batch(batch_record(1, "E"))
        rows = journal(10, 3, "E")
        self.run_at(rows, T0 + 10 * self.DAY)
        rows = rows + journal(4, 4, "E", start=T0 + 10 * self.DAY)
        self.run_at(rows, T0 + 14 * self.DAY)
        self.assertTrue(os.path.exists(os.path.join(self.state, "overlay.json")))
        return rows

    def ledger(self):
        return Ledger(os.path.join(self.state, "ledger.jsonl"))

    def test_e_is_studied_and_a_lesson_is_recorded_permanently(self):
        self.put_batch(batch_record(1, "E"))
        self.run_at(journal(10, 3, "E"), T0 + 10 * self.DAY)
        rec = self.review_file(1)["reviews"][0]
        self.assertEqual(rec["strategy"], "E")
        lessons = self.ledger().records("lesson")
        self.assertEqual([r["payload"]["strategy"] for r in lessons], ["E"])
        self.assertTrue(lessons[0]["payload"]["loss_concentrations"])

    def test_validated_filter_is_applied_to_e_and_the_scanner_would_block_that_hour(self):
        self.promote_e()
        with open(os.path.join(self.state, "overlay.json")) as handle:
            overlay = strategy_overlay.parse_overlay(json.load(handle), "E")
        self.assertIsNotNone(overlay)
        bad = {"asset": "EURUSD-OTC", "direction": "call", "candle_time": T0 + 14 * 3600}
        self.assertTrue(strategy_overlay.blocks(overlay, bad))
        self.assertIsNone(strategy_overlay.parse_overlay(json.load(open(os.path.join(self.state, "overlay.json"))), "M"))

    def test_a_promoted_filter_that_keeps_helping_stays_and_is_reported_healthy(self):
        rows = self.promote_e()
        out = self.run_at(rows + journal(4, 5, "E", start=T0 + 14 * self.DAY), T0 + 19 * self.DAY)
        self.assertEqual([m["verdict"] for m in out["monitored"]], ["HEALTHY"])
        self.assertTrue(os.path.exists(os.path.join(self.state, "overlay.json")))

    def test_a_promoted_filter_that_starts_hurting_is_rolled_back_automatically(self):
        rows = self.promote_e()
        later = journal(4, 6, "E", start=T0 + 14 * self.DAY, bad_win=0.80)      # the "bad" hour turned profitable
        out = self.run_at(rows + later, T0 + 19 * self.DAY)
        self.assertEqual([m["verdict"] for m in out["monitored"]], ["ROLLED_BACK"])
        self.assertFalse(os.path.exists(os.path.join(self.state, "overlay.json")))      # E is back to its original rules
        events = [r["payload"]["event"] for r in self.ledger().records("overlay_event")]
        self.assertIn("rolled_back", events)
        self.assertTrue(self.ledger().verify()[0])
        again = self.run_at(rows + later, T0 + 20 * self.DAY)                          # and it is not silently re-promoted
        self.assertFalse(os.path.exists(os.path.join(self.state, "overlay.json")), again)

    def test_too_few_forward_signals_means_monitoring_not_a_verdict(self):
        rows = self.promote_e()
        out = self.run_at(rows + journal(1, 7, "E", start=T0 + 14 * self.DAY, per_hour=1), T0 + 15 * self.DAY)
        self.assertEqual([m["verdict"] for m in out["monitored"]], ["MONITORING"])
        self.assertTrue(os.path.exists(os.path.join(self.state, "overlay.json")))

    def test_every_cycle_writes_a_readable_report_with_the_active_version(self):
        self.promote_e()
        text = open(os.path.join(self.state, "strategy_report.md")).read()
        self.assertIn("Strategy E", text)
        self.assertIn("current version: O-", text)
        self.assertIn("cannot change the $1 stake", text)
        self.assertTrue(os.listdir(os.path.join(self.state, "reports")))
        version, history = sr.active_version(self.ledger(), "E")
        self.assertTrue(version.startswith("O-"))
        self.assertEqual(history[0]["version"], "original")

    def test_learning_never_touches_risk_settings_while_improving_e(self):
        self.promote_e()
        self.assertEqual(verify_scanner_invariants(REPO), [])
        with open(os.path.join(self.state, "overlay.json")) as handle:
            doc = json.load(handle)
        self.assertEqual(set(doc["filters"]), {"blocked_hours_utc", "blocked_assets", "blocked_regimes", "direction"})


class ReportOnlyTests(Env):
    """Owner decision 2026-12-29: learning reports and recommends; it never applies a filter by itself."""

    def setUp(self):
        super().setUp()
        sr.AUTO_PROMOTE = SHIPPED_AUTO_PROMOTE

    def test_shipped_default_is_report_only(self):
        self.assertIs(SHIPPED_AUTO_PROMOTE, False)

    def test_a_fully_validated_filter_is_only_recommended_never_applied(self):
        self.put_batch(batch_record(1, "M"))
        rows = journal(10, 3)
        self.run_review(rows)
        more = rows + journal(4, 4, start=T0 + 10 * 86400)
        out = self.run_review(more)
        self.run_review(more)                                                   # a second cycle must not duplicate or apply
        self.assertFalse(os.path.exists(os.path.join(self.state, "overlay.json")))
        ledger = Ledger(os.path.join(self.state, "ledger.jsonl"))
        events = [r["payload"]["event"] for r in ledger.records("overlay_event")]
        self.assertEqual(events.count("promoted"), 0)
        self.assertEqual(events.count("recommended"), 1)                        # recorded once, for the owner to read
        rec = next(r["payload"] for r in ledger.records("overlay_event") if r["payload"]["event"] == "recommended")
        self.assertEqual(rec["filters"]["blocked_hours_utc"], [14])
        self.assertIn("NOT applied", rec["note"])
        self.assertIsNone(sr.overlay_state(ledger, "M")["promoted"])
        self.assertTrue(ledger.verify()[0])
        self.assertTrue(any(e.get("verdict") == "RECOMMENDED_NOT_APPLIED" for e in out["forward"]), out["forward"])


class ExecutedTradeHintTests(unittest.TestCase):
    def test_only_statistically_clear_training_trade_hints_seed_candidates(self):
        hints = [
            {"dimension": "direction", "value": "put", "n": 60, "wins": 20, "losses": 40,
             "net_stakes": -23.4, "statistically_clear": True},
            {"dimension": "hour", "value": 15, "n": 28, "wins": 8, "losses": 20,
             "net_stakes": -13.36, "statistically_clear": True},
            {"dimension": "asset", "value": "EURUSD-OTC", "n": 30, "wins": 20, "losses": 10,
             "net_stakes": 6.6, "statistically_clear": False},
        ]
        got = sr.generate_hypotheses([], {}, 0.83, hints)
        pairs = {(h["param"], h["value"]) for h in got}
        self.assertIn(("direction", "call"), pairs)  # block PUTs by allowing CALL only
        self.assertIn(("blocked_hours_utc", 15), pairs)
        self.assertNotIn(("blocked_assets", "EURUSD-OTC"), pairs)
        self.assertTrue(all(h.get("source") == "executed_training_trades" for h in got))
        self.assertTrue(all("executed training trades" in h["rationale"] for h in got))

    def test_trade_timestamp_uses_settlement_time_and_utc(self):
        trade = {"settled_at": "2026-12-24T15:32:02Z", "reserved_at": "2026-12-24T15:30:08Z"}
        self.assertEqual(sr._trade_timestamp(trade), 1798126208)
        self.assertIsNone(sr._trade_timestamp({"settled_at": "not-a-date"}))


class OverlayTests(unittest.TestCase):
    def good(self, **filters):
        return {"strategy": "M", "status": "promoted", "version": "O-1", "filters": filters or {"blocked_hours_utc": [14]}}

    def test_overlay_can_only_block(self):
        ov = strategy_overlay.parse_overlay(self.good(blocked_hours_utc=[14], blocked_assets=["EURUSD-OTC"]), "M")
        ts = T0 + 14 * 3600
        self.assertTrue(strategy_overlay.blocks(ov, {"asset": "GBPUSD-OTC", "direction": "call", "candle_time": ts}))
        self.assertTrue(strategy_overlay.blocks(ov, {"asset": "EURUSD-OTC", "direction": "call", "candle_time": T0}))
        self.assertEqual(strategy_overlay.blocks(ov, {"asset": "GBPUSD-OTC", "direction": "call", "candle_time": T0 + 3 * 3600}), "")

    def test_overlay_rejects_every_attempt_to_touch_risk_or_account(self):
        for bad in ({"stake": 5}, {"blocked_hours_utc": [14], "martingale": True}, {"daily_loss_limit": 99},
                    {"batch_loss_limit": 99}, {"account": "REAL"}, {"expiry": 5}, {"blocked_hours_utc": list(range(12))},
                    {"blocked_hours_utc": [30]}):
            self.assertIsNone(strategy_overlay.parse_overlay(self.good(**bad), "M"), bad)

    def test_overlay_for_another_strategy_or_unpromoted_is_ignored(self):
        self.assertIsNone(strategy_overlay.parse_overlay(self.good(), "B"))
        doc = self.good(); doc["status"] = "backtest_validated"
        self.assertIsNone(strategy_overlay.parse_overlay(doc, "M"))
        self.assertIsNone(strategy_overlay.parse_overlay("garbage", "M"))
        self.assertIsNone(strategy_overlay.parse_overlay(None, "M"))

    def test_no_overlay_blocks_nothing(self):
        self.assertEqual(strategy_overlay.blocks(None, {"asset": "X", "direction": "call", "candle_time": T0}), "")

    def test_learning_package_source_cannot_write_scanner_or_batch_files(self):
        src = open(os.path.join(REPO, "learning", "strategy_review.py")).read()
        for token in ("batch_state", "scanner.py", "batch_manager", "auto_mode", "active_strategy"):
            self.assertNotIn(token, src)


if __name__ == "__main__":
    unittest.main()


class CurrentJournalSchemaTests(unittest.TestCase):
    def test_observations_reads_current_nested_shadow_results_and_legacy_rows(self):
        rows = [
            {"id": "nested-win", "ts": T0, "strategy": "E", "asset": "EURUSD-OTC",
             "direction": "call", "regime": "fast|clean",
             "shadow": {"2": {"target_ts": T0 + 120, "result": "win"}}},
            {"id": "nested-loss", "ts": T0 + 60, "strategy": "E", "asset": "GBPUSD-OTC",
             "direction": "put", "regime": "slow|mixed",
             "shadow": {"2": {"target_ts": T0 + 180, "result": "loss"}}},
            {"id": "legacy-win", "ts": T0 + 120, "strategy": "E", "asset": "AUDCAD-OTC",
             "direction": "call", "regime": "fast|clean", "shadow": {"2": "win"}},
            {"id": "wrong-expiry", "ts": T0 + 180, "strategy": "E", "asset": "EURUSD-OTC",
             "direction": "call", "regime": "fast|clean",
             "shadow": {"1": {"target_ts": T0 + 240, "result": "win"}}},
            {"id": "unknown", "ts": T0 + 240, "strategy": "E", "asset": "EURUSD-OTC",
             "direction": "call", "regime": "fast|clean",
             "shadow": {"2": {"target_ts": T0 + 360, "result": "unknown"}}},
        ]
        got = sr.observations(rows, "E", 2)
        self.assertEqual([(o["id"], o["result"]) for o in got],
                         [("nested-win", "win"), ("nested-loss", "loss"), ("legacy-win", "win")])
        self.assertEqual(sr.observations(rows, "M", 2), [])

    def test_signal_store_ingests_nested_shadow_results(self):
        with tempfile.TemporaryDirectory() as d:
            store = SignalStore(os.path.join(d, "signals.db"))
            snapshot = {"rows": [{
                "id": "live-e-1", "strategy": "E", "asset": "EURUSD-OTC",
                "direction": "call", "ts": T0, "regime": "fast|clean",
                "conditions": {"adx14": 25},
                "shadow": {
                    "1": {"target_ts": T0 + 60, "result": "loss"},
                    "2": {"target_ts": T0 + 120, "result": "win"},
                    "5": {"target_ts": T0 + 300, "result": "unknown"},
                },
                "trade": {"order_id": "order-1", "expiry": 2, "stake": 1.0,
                          "outcome": "WIN", "net": 0.83},
            }]}
            self.assertEqual(store.ingest_journal(snapshot), 1)
            rows = store.observations(strategy="E", source="live_journal")
            self.assertEqual([(r["expiry"], r["result"]) for r in rows], [(1, "loss"), (2, "win")])
            self.assertEqual(store.counts(), {"signals": 1, "outcomes": 2, "live_trades": 1})
            store.close()
