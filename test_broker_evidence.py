import unittest

from learning.broker_evidence import build_executed_evidence, summarize_actual


class BrokerEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"id": "j1", "ts": 1000, "conditions": {"adx14": 24},
             "shadow": {"2": "win"}, "trade": {"order_id": "o1", "expiry": 2, "outcome": "WIN", "net": 0.83}},
            {"id": "j2", "ts": 2000, "conditions": {"adx14": 18},
             "shadow": {"2": "win"}, "trade": {"order_id": "o2", "expiry": 2, "outcome": "WIN", "net": -1.0}},
        ]
        self.batches = [{"batch": 1, "status": "closed", "trades": [
            {"key": "k1", "order_id": "o1", "journal_id": "j1", "state": "won", "profit": 0.83,
             "strategy": "E", "asset": "EURUSD", "direction": "call", "expiry": 2, "reserved_at": "1970-01-01T00:16:40Z"},
            {"key": "k2", "order_id": "o2", "journal_id": "j2", "state": "lost", "profit": -1.0,
             "strategy": "E", "asset": "GBPUSD", "direction": "put", "expiry": 2, "reserved_at": "1970-01-01T00:33:20Z"},
            {"key": "k3", "order_id": "o3", "journal_id": "", "state": "won", "profit": 0.75,
             "strategy": "E", "asset": "AUDCAD", "direction": "call", "expiry": 2, "reserved_at": "1970-01-01T00:50:00Z"},
        ]}]

    def test_batch_broker_result_is_authoritative_and_journal_mismatch_is_reported(self):
        result = build_executed_evidence(self.batches, self.rows)
        by_id = {t["order_id"]: t for t in result["trades"]}
        self.assertEqual(by_id["o2"]["result"], "loss")
        self.assertTrue(by_id["o2"]["shadow_result_mismatch"])
        self.assertTrue(by_id["o2"]["journal_result_mismatch"])
        self.assertEqual(by_id["o2"]["conditions"]["adx14"], 18)

    def test_missing_journal_does_not_discard_actual_trade(self):
        result = build_executed_evidence(self.batches, self.rows)
        trade = next(t for t in result["trades"] if t["order_id"] == "o3")
        self.assertEqual(trade["result"], "win")
        self.assertEqual(trade["link_status"], "missing_journal_id")
        self.assertEqual(result["by_strategy"]["E"]["journal_missing"], 1)

    def test_missing_broker_order_ids_are_retained_but_never_linked(self):
        batch = {"batch": 3, "status": "closed", "trades": [
            {"journal_id": "j1", "state": "won", "profit": 0.75, "strategy": "E"},
            {"journal_id": "j2", "state": "lost", "profit": -1.0, "strategy": "E"},
        ]}
        result = build_executed_evidence([batch], self.rows)
        self.assertEqual(len(result["trades"]), 2)
        self.assertEqual([t["link_status"] for t in result["trades"]],
                         ["order_id_missing", "order_id_missing"])
        self.assertEqual(result["duplicate_orders"], [])
        self.assertEqual(result["by_strategy"]["E"]["journal_linked"], 0)

    def test_journal_row_without_its_broker_order_id_is_not_linked(self):
        rows = [{"id": "j1", "ts": 1000, "trade": {"outcome": "WIN"}}]
        trade = {"order_id": "o1", "journal_id": "j1", "state": "won", "profit": 0.75}
        result = build_executed_evidence([{"batch": 1, "trades": [trade]}], rows)
        self.assertEqual(result["trades"][0]["link_status"], "journal_order_id_missing")
        self.assertEqual(result["trades"][0]["conditions"], {})

    def test_order_id_mismatch_is_not_used_as_market_context(self):
        rows = [dict(self.rows[0], trade={"order_id": "different-order", "outcome": "WIN"})]
        result = build_executed_evidence([{"batch": 1, "trades": [self.batches[0]["trades"][0]]}], rows)
        trade = result["trades"][0]
        self.assertEqual(trade["link_status"], "order_id_mismatch")
        self.assertEqual(trade["conditions"], {})
        self.assertIsNone(trade["shadow_result"])

    def test_duplicate_broker_order_is_counted_once_and_reported(self):
        batches = self.batches + [{"batch": 2, "status": "closed", "trades": [dict(self.batches[0]["trades"][0], batch=2)]}]
        result = build_executed_evidence(batches, self.rows)
        self.assertEqual(len(result["trades"]), 3)
        self.assertEqual(len(result["duplicate_orders"]), 1)

    def test_non_finite_profit_and_invalid_stake_are_quarantined_as_missing(self):
        batch = {"batch": 4, "status": "closed", "trades": [
            {"order_id": "bad-values", "journal_id": "j1", "state": "won",
             "profit": float("nan"), "stake": 0, "strategy": "E"},
        ]}
        trade = build_executed_evidence([batch], self.rows)["trades"][0]
        self.assertIsNone(trade["profit"])
        self.assertIsNone(trade["stake"])
        summary = summarize_actual([trade])
        self.assertFalse(summary["profit_values_complete"])
        self.assertIsNone(summary["net"])

    def test_incomplete_realised_net_is_not_reported_as_complete_total(self):
        trades = build_executed_evidence(self.batches, self.rows)["trades"]
        trades[0]["profit"] = None
        summary = summarize_actual(trades)
        self.assertFalse(summary["profit_values_complete"])
        self.assertIsNone(summary["net"])
        self.assertIsNone(summary["expectancy"])
        self.assertIsNone(summary["profit_factor"])
        self.assertIsNone(summary["max_drawdown"])

    def test_conflicting_duplicate_order_is_quarantined_with_both_records(self):
        original = self.batches[0]["trades"][0]
        duplicate = dict(original, profit=-1.0, state="lost")
        batches = [
            {"batch": 1, "status": "closed", "trades": [original]},
            {"batch": 2, "status": "closed", "trades": [duplicate]},
        ]
        result = build_executed_evidence(batches, self.rows)
        self.assertEqual(len(result["trades"]), 1)
        self.assertEqual(len(result["duplicate_orders"]), 1)
        conflict = result["duplicate_orders"][0]
        self.assertTrue(conflict["conflict"])
        self.assertEqual(conflict["first_record"]["profit"], original["profit"])
        self.assertEqual(conflict["duplicate_record"]["profit"], -1.0)

    def test_actual_summary_uses_recorded_broker_net_not_assumed_payout(self):
        summary = summarize_actual(build_executed_evidence(self.batches, self.rows)["trades"])
        self.assertEqual(summary["net"], 0.58)
        self.assertEqual(summary["wins"], 2)
        self.assertEqual(summary["losses"], 1)
        self.assertTrue(summary["profit_values_complete"])


if __name__ == "__main__":
    unittest.main()
