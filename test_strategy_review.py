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
                         "conditions": {}, "shadow": {"1": res, "2": res, "5": res}})
    return rows


def write_journal(path, rows):
    with open(path, "w") as handle:
        json.dump({"schema": 1, "rows": rows}, handle)


def batch_record(number, strategy="M", losses=20, stop="loss_limit", hour=14):
    expiry = {"B": 2, "M": 1, "E": 2, "F": 2}.get(strategy, 2)
    trades = [{"key": f"k{number}-{i}", "order_id": f"o{number}-{i}", "state": "lost", "stake": 1.0, "profit": -1.0, "strategy": strategy,
               "asset": ASSETS[i % 4], "direction": "call", "expiry": expiry, "regime": "trend", "hour": hour} for i in range(losses)]
    return {"batch": number, "status": "closed", "stop_reason": stop, "net": -float(losses), "trades": trades}


class Env(unittest.TestCase):
    def setUp(self):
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

    def add_forward_batches(self, rows, strategy, start_ts, start_batch=2, expiry=None):
        expiry = expiry or {"B": 2, "M": 1, "E": 2, "F": 2}.get(strategy, 2)
        selected, seen_hours = [], set()
        for row in sorted(rows, key=lambda item: item["ts"]):
            if int(row["ts"]) < int(start_ts) or row.get("strategy") != strategy:
                continue
            hour_key = (time.strftime("%Y-%m-%d", time.gmtime(row["ts"])), time.gmtime(row["ts"]).tm_hour)
            if hour_key[1] != 14 and hour_key in seen_hours:
                continue
            seen_hours.add(hour_key)
            outcome = (row.get("shadow") or {}).get(str(expiry))
            if outcome not in ("win", "loss", "draw"):
                continue
            selected.append((row, outcome))
        batches = []
        for offset in range(0, len(selected), 96):
            batch_number = start_batch + len(batches)
            trades = []
            for index, (row, outcome) in enumerate(selected[offset:offset + 96]):
                order_id = f"fw-{strategy}-{batch_number}-{index}"
                profit = 0.83 if outcome == "win" else -1.0 if outcome == "loss" else 0.0
                row["trade"] = {"order_id": order_id, "expiry": expiry, "stake": 1.0,
                                "outcome": outcome.upper(), "net": profit}
                trades.append({"key": order_id, "order_id": order_id, "journal_id": row["id"],
                               "state": {"win": "won", "loss": "lost", "draw": "draw"}[outcome],
                               "stake": 1.0, "profit": profit, "strategy": strategy, "asset": row["asset"],
                               "direction": row["direction"], "expiry": expiry, "regime": row["regime"],
                               "hour": time.gmtime(row["ts"]).tm_hour,
                               "reserved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(row["ts"])),
                               "settled_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(row["ts"] + expiry * 60))})
            if trades:
                record = {"batch": batch_number, "status": "closed", "stop_reason": "profit_target",
                          "net": round(sum(t["profit"] for t in trades), 2), "trades": trades}
                self.put_batch(record)
                batches.append(record)
        return batches


class ReviewTests(Env):
    def test_loads_and_deduplicates_persisted_scan_decisions_across_shards(self):
        folder = tempfile.mkdtemp()
        one = {"id": "decision-1", "ts": 100, "strategy": "E", "asset": "EURUSD",
               "status": "rejected", "reason": "trend conflict"}
        two = {"id": "decision-2", "ts": 200, "strategy": "E", "asset": "GBPUSD",
               "status": "queued_for_execution", "reason": ""}
        for name, decisions in (("a.json", [one]), ("b.json", [one, two])):
            with open(os.path.join(folder, name), "w") as handle:
                json.dump({"decisions": decisions}, handle)
        rows = sr.load_journal_decisions([os.path.join(folder, "*.json")])
        self.assertEqual([row["id"] for row in rows], ["decision-1", "decision-2"])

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
        self.assertEqual(rec["reviews"][0]["executed"]["net"], -20.0)
        self.assertEqual(rec["reviews"][0]["executed"]["wins"], 0)
        self.assertEqual(rec["reviews"][0]["broker_evidence"]["journal_missing"], 20)
        self.assertEqual(rec["reviews"][0]["loss_concentrations"], [])  # unlinked trades are reporting-only, not learning input
        self.assertIn("shadow candle outcomes", rec["reviews"][0]["candidate_test_basis"])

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
        more = rows + journal(14, 4, start=T0 + 10 * 86400)
        self.add_forward_batches(more, "M", T0 + 10 * 86400, start_batch=2)
        out = self.run_review(more)
        self.assertTrue(any(f["verdict"] == "FORWARD_VALIDATED" for f in out["forward"]), out["forward"])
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
        tested = [r["payload"] for r in ledger.records("overlay_event")
                  if r["payload"].get("event") == "tested" and r["payload"].get("candidate_id") == hyp[0]["id"]]
        self.assertEqual(len(tested), 1)  # forward trades must never be recycled into historical validation

    def test_unlinked_forward_broker_trade_blocks_promotion(self):
        self.put_batch(batch_record(1, "M"))
        rows = journal(10, 3)
        self.run_review(rows)
        later = journal(14, 4, start=T0 + 10 * 86400)
        combined = rows + later
        batches = self.add_forward_batches(combined, "M", T0 + 10 * 86400, start_batch=2)
        first_path = os.path.join(self.batches, f"batch-{batches[0]['batch']:04d}.json")
        with open(first_path) as handle:
            broken = json.load(handle)
        broken["trades"][0]["journal_id"] = ""
        self.put_batch(broken)
        out = self.run_review(combined)
        self.assertFalse(os.path.exists(os.path.join(self.state, "overlay.json")))
        self.assertTrue(any(f["verdict"] == "PENDING" and f.get("invalid_links", 0) > 0 for f in out["forward"]), out["forward"])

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
        forward_rows = rows + later
        self.add_forward_batches(forward_rows, "M", T0 + 10 * 86400, start_batch=2)
        self.run_review(forward_rows)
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
        rows = rows + journal(14, 4, "E", start=T0 + 10 * self.DAY)
        self.add_forward_batches(rows, "E", T0 + 10 * self.DAY, start_batch=2)
        self.run_at(rows, T0 + 24 * self.DAY)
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
        later = journal(14, 5, "E", start=T0 + 24 * self.DAY)
        combined = rows + later
        self.add_forward_batches(combined, "E", T0 + 24 * self.DAY, start_batch=10)
        out = self.run_at(combined, T0 + 38 * self.DAY)
        self.assertEqual([m["verdict"] for m in out["monitored"]], ["HEALTHY"])
        self.assertTrue(os.path.exists(os.path.join(self.state, "overlay.json")))
        tested_before = sum(1 for record in self.ledger().records("overlay_event") if record["payload"]["event"] == "monitor_tested")
        self.run_at(combined, T0 + 39 * self.DAY)
        tested_after = sum(1 for record in self.ledger().records("overlay_event") if record["payload"]["event"] == "monitor_tested")
        self.assertEqual(tested_after, tested_before)  # no repeated significance test on unchanged broker data

    def test_a_promoted_filter_that_starts_hurting_is_rolled_back_automatically(self):
        rows = self.promote_e()
        later = journal(14, 6, "E", start=T0 + 24 * self.DAY, bad_win=0.80)      # the "bad" hour turned profitable
        combined = rows + later
        self.add_forward_batches(combined, "E", T0 + 24 * self.DAY, start_batch=10)
        out = self.run_at(combined, T0 + 38 * self.DAY)
        self.assertEqual([m["verdict"] for m in out["monitored"]], ["ROLLED_BACK"])
        self.assertFalse(os.path.exists(os.path.join(self.state, "overlay.json")))      # E is back to its original rules
        events = [r["payload"]["event"] for r in self.ledger().records("overlay_event")]
        self.assertIn("rolled_back", events)
        self.assertTrue(self.ledger().verify()[0])
        again = self.run_at(combined, T0 + 39 * self.DAY)                          # and it is not silently re-promoted
        self.assertFalse(os.path.exists(os.path.join(self.state, "overlay.json")), again)

    def test_shadow_only_results_cannot_monitor_or_roll_back_a_promoted_filter(self):
        rows = self.promote_e()
        later = journal(14, 9, "E", start=T0 + 24 * self.DAY, bad_win=0.80)
        combined = rows + later
        out = self.run_at(combined, T0 + 38 * self.DAY)
        self.assertEqual([m["verdict"] for m in out["monitored"]], ["MONITORING"])
        self.assertTrue(os.path.exists(os.path.join(self.state, "overlay.json")))

    def test_too_few_forward_signals_means_monitoring_not_a_verdict(self):
        rows = self.promote_e()
        later = journal(1, 7, "E", start=T0 + 24 * self.DAY, per_hour=1)
        combined = rows + later
        self.add_forward_batches(combined, "E", T0 + 24 * self.DAY, start_batch=10)
        out = self.run_at(combined, T0 + 25 * self.DAY)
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
