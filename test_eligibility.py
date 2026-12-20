import json
import os
import tempfile
import unittest

from learning.eligibility import build_eligibility_report, evaluate_strategy, load_active_strategy
from learning.criteria import Criteria
from learning import strategy_review


def make_trades(n=200, result="win"):
    assets = ("EURUSD", "GBPUSD", "USDJPY")
    rows = []
    for i in range(n):
        hour = 1 if i % 2 else 13
        regime = "trend" if i % 2 else "range"
        profit = 0.83 if result == "win" else -1.0 if result == "loss" else 0.0
        rows.append({"order_id": f"order-{i}", "journal_id": f"journal-{i}", "link_status": "linked",
                     "journal_result_mismatch": False, "strategy": "E", "asset": assets[i % 3],
                     "direction": "call", "regime": regime, "hour": hour, "signal_ts": 1_800_000_000 + (i // 20) * 86400 + (i % 20) * 3600,
                     "result": result, "profit": profit})
    return rows


class StrategyEligibilityTests(unittest.TestCase):
    def test_no_broker_trades_is_research_only(self):
        result = evaluate_strategy([])
        self.assertEqual(result["status"], "research_only")
        self.assertEqual(result["no_trade_baseline_expectancy"], 0.0)

    def test_200_stable_linked_profitable_broker_trades_can_be_eligible(self):
        result = evaluate_strategy(make_trades(), is_incumbent=True)
        self.assertEqual(result["status"], "eligible", result["reasons"])
        self.assertEqual(result["summary"]["n"], 200)
        self.assertTrue(result["stability"]["stable"])
        self.assertEqual(result["data_quality"]["link_coverage"], 1.0)

    def test_incomplete_realised_net_never_looks_like_complete_eligibility_evidence(self):
        rows = make_trades()
        rows[0]["profit"] = None
        result = evaluate_strategy(rows, is_incumbent=True)
        self.assertEqual(result["status"], "forward_testing")
        self.assertFalse(result["summary"]["net_values_complete"])
        self.assertIsNone(result["summary"]["net"])
        self.assertIsNone(result["summary"]["expectancy"])
        self.assertIsNone(result["summary"]["profit_factor"])
        self.assertIsNone(result["summary"]["max_drawdown"])
        self.assertEqual(result["data_quality"]["missing_realised_net"], 1)

    def test_candidate_without_same_day_incumbent_comparison_is_not_eligible(self):
        result = evaluate_strategy(make_trades())
        self.assertEqual(result["status"], "forward_testing")
        self.assertTrue(any("incumbent" in reason for reason in result["reasons"]))

    def test_closed_batches_only_are_used_for_eligibility(self):
        batch = {"batch": 1, "status": "running", "trades": [{"order_id": "o1", "journal_id": "j1",
                 "state": "won", "profit": 0.83, "strategy": "E", "asset": "EURUSD",
                 "direction": "call", "expiry": 2, "regime": "trend", "hour": 10}]}
        report = build_eligibility_report([batch], [], active_strategy="E")
        self.assertEqual(report["strategies"]["E"]["status"], "research_only")

    def test_weak_broker_results_are_suspended(self):
        result = evaluate_strategy(make_trades(result="loss"))
        self.assertEqual(result["status"], "suspended")

    def test_missing_journal_link_blocks_eligibility(self):
        rows = make_trades()
        rows[0]["link_status"] = "missing_journal_id"
        rows[0]["journal_id"] = ""
        result = evaluate_strategy(rows)
        self.assertEqual(result["status"], "forward_testing")
        self.assertLess(result["data_quality"]["link_coverage"], 1.0)

    def test_unlinked_losses_cannot_suspend_strategy_or_inflate_eligibility_sample(self):
        rows = make_trades(result="win")
        unlinked_losses = make_trades(100, result="loss")
        for row in unlinked_losses:
            row["link_status"] = "missing_journal_id"
            row["journal_id"] = ""
        result = evaluate_strategy(rows + unlinked_losses, is_incumbent=True)
        self.assertEqual(result["status"], "forward_testing")
        self.assertEqual(result["summary"]["n"], 200)
        self.assertGreater(result["summary"]["expectancy"], 0)
        self.assertEqual(result["data_quality"]["total"], 300)
        self.assertEqual(result["data_quality"]["linked"], 200)
        self.assertEqual(result["data_quality"]["unlinked_quarantined"], 100)
        self.assertEqual(result["data_quality"]["link_coverage"], 200 / 300)
        self.assertTrue(any("quarantined" in reason for reason in result["reasons"]))

    def test_single_asset_session_and_regime_is_not_stable(self):
        rows = make_trades()
        for row in rows:
            row["asset"], row["hour"], row["regime"] = "EURUSD", 1, "trend"
        result = evaluate_strategy(rows)
        self.assertEqual(result["status"], "forward_testing")
        self.assertFalse(result["stability"]["stable"])

    def test_retired_requires_an_explicit_manual_status(self):
        result = evaluate_strategy(make_trades(), manual_status="retired")
        self.assertEqual(result["status"], "retired")

    def test_report_compares_to_incumbent_without_changing_selection(self):
        batch = {"batch": 1, "status": "closed", "trades": [{"order_id": "o1", "journal_id": "j1", "state": "won",
                 "profit": 0.83, "strategy": "E", "asset": "EURUSD", "direction": "call",
                 "expiry": 2, "regime": "trend", "hour": 10}]}
        journal = [{"id": "j1", "strategy": "E", "asset": "EURUSD", "direction": "call", "ts": 1_800_000_000,
                    "regime": "trend", "trade": {"order_id": "o1", "outcome": "WIN", "net": 0.83}}]
        report = build_eligibility_report([batch], journal, active_strategy="E")
        self.assertEqual(report["active_strategy"], "E")
        self.assertTrue(report["strategies"]["E"]["active_strategy"])
        self.assertFalse(report["selection_changed"])

    def test_learning_cycle_writes_eligibility_report_and_keeps_selection_read_only(self):
        root = os.path.dirname(os.path.abspath(__file__))
        temp = tempfile.mkdtemp()
        batches = os.path.join(temp, "batches")
        state = os.path.join(temp, "learning")
        os.makedirs(batches)
        journal_path = os.path.join(temp, "journal.json")
        with open(journal_path, "w") as handle:
            json.dump({"rows": [], "pending": []}, handle)
        active_path = os.path.join(temp, "active_strategy.json")
        with open(active_path, "w") as handle:
            json.dump({"strategy": "E"}, handle)
        out = strategy_review.review_pending_batches(state, batches, [journal_path],
                                                      repo_dir=root, active_strategy_file=active_path)
        self.assertEqual(out["strategy_eligibility"]["active_strategy"], "E")
        self.assertFalse(out["strategy_eligibility"]["selection_changed"])
        self.assertTrue(os.path.exists(os.path.join(state, "strategy_eligibility.json")))
        report = open(os.path.join(state, "strategy_report.md")).read()
        self.assertIn("Strategy eligibility (broker-confirmed results only)", report)
        self.assertIn("This report does not change it", report)

    def test_active_strategy_is_read_only_and_validated(self):
        path = os.path.join(tempfile.mkdtemp(), "active_strategy.json")
        with open(path, "w") as handle:
            json.dump({"strategy": "e"}, handle)
        self.assertEqual(load_active_strategy(path), "E")
        with open(path, "w") as handle:
            json.dump({"strategy": "LIVE"}, handle)
        self.assertEqual(load_active_strategy(path), "")


if __name__ == "__main__":
    unittest.main()
