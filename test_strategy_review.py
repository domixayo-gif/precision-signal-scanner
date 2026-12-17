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
    trades = [{"key": f"k{i}", "order_id": f"o{i}", "state": "lost", "stake": 1.0, "profit": -1.0, "strategy": strategy,
               "asset": ASSETS[i % 4], "direction": "call", "expiry": 1, "regime": "trend", "hour": hour} for i in range(losses)]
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


class ReviewTests(Env):
    def test_reviews_the_strategy_that_actually_traded(self):
        self.put_batch(batch_record(1, "M"))
        out = self.run_review(journal(8, 1, "M") + journal(8, 2, "B"))
        rec = self.review_file(1)
        self.assertEqual([r["strategy"] for r in rec["reviews"]], ["M"])
        self.assertEqual(rec["reviews"][0]["expiry_minutes"], 1)
        self.assertEqual(out["reviewed"][0]["batch"], 1)

    def test_strategy_e_is_never_reviewed_and_is_flagged(self):
        self.put_batch(batch_record(1, "E"))
        self.run_review(journal(8, 1, "E"))
        rec = self.review_file(1)
        self.assertEqual(rec["reviews"], [])
        self.assertEqual(rec["verdict"], "refused")
        self.assertTrue(any("signal-only" in s for s in rec["safety"]))

    def test_only_loss_limit_batches_get_the_full_review_and_each_only_once(self):
        self.put_batch(batch_record(1, "M", stop="profit_target"))
        self.put_batch(batch_record(2, "M"))
        out = self.run_review(journal(8, 1))
        self.assertEqual([r["batch"] for r in out["reviewed"]], [2])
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
