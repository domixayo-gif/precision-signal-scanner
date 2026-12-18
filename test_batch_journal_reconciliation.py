import unittest

from batch_journal_reconciliation import (
    BatchJournalReconciliationError,
    reconcile_batch_journal,
)


class FakeJournal:
    def __init__(self, rows):
        self.rows = {row["id"]: row for row in rows}

    def get_row(self, journal_id):
        return self.rows.get(journal_id)

    def mark_traded(self, journal_id, order_id, expiry, stake):
        self.rows[journal_id]["trade"] = {
            "order_id": str(order_id), "expiry": int(expiry), "stake": float(stake),
            "outcome": None, "net": None,
        }

    def record_trade_result(self, order_id, outcome, net):
        for row in self.rows.values():
            trade = row.get("trade") or {}
            if trade.get("order_id") == str(order_id):
                trade["outcome"], trade["net"] = outcome, float(net)
                return


def batch_trade(**overrides):
    value = {
        "key": "k1", "journal_id": "j1", "order_id": "o1", "state": "won",
        "expiry": 2, "stake": 1.0, "profit": 0.83,
    }
    value.update(overrides)
    return value


class BatchJournalReconciliationTests(unittest.TestCase):
    def test_repairs_missing_order_link_and_settled_result_from_batch_truth(self):
        journal = FakeJournal([{"id": "j1", "trade": None}])
        result = reconcile_batch_journal([batch_trade()], journal)
        self.assertEqual(result, {"checked": 1, "repaired_order_links": 1, "repaired_results": 1, "unlinked_settled": 0})
        self.assertEqual(journal.get_row("j1")["trade"], {
            "order_id": "o1", "expiry": 2, "stake": 1.0, "outcome": "WIN", "net": 0.83,
        })

    def test_existing_matching_link_and_result_are_idempotent(self):
        journal = FakeJournal([{"id": "j1", "trade": {
            "order_id": "o1", "expiry": 2, "stake": 1.0, "outcome": "WIN", "net": 0.83,
        }}])
        result = reconcile_batch_journal([batch_trade()], journal)
        self.assertEqual(result, {"checked": 1, "repaired_order_links": 0, "repaired_results": 0, "unlinked_settled": 0})

    def test_settled_trade_with_missing_journal_row_is_quarantined_not_used_for_learning(self):
        result = reconcile_batch_journal([batch_trade()], FakeJournal([]))
        self.assertEqual(result, {
            "checked": 1, "repaired_order_links": 0, "repaired_results": 0, "unlinked_settled": 1,
        })

    def test_settled_trade_with_missing_journal_id_is_quarantined(self):
        result = reconcile_batch_journal([batch_trade(journal_id="")], FakeJournal([]))
        self.assertEqual(result["unlinked_settled"], 1)
        self.assertEqual(result["checked"], 1)

    def test_open_trade_with_missing_journal_id_still_blocks_reconciliation(self):
        with self.assertRaisesRegex(BatchJournalReconciliationError, "has no journal ID"):
            reconcile_batch_journal([batch_trade(journal_id="", state="open", profit=None)], FakeJournal([]))

    def test_missing_journal_row_for_open_trade_still_blocks_reconciliation(self):
        with self.assertRaisesRegex(BatchJournalReconciliationError, "is missing"):
            reconcile_batch_journal([batch_trade(state="open", profit=None)], FakeJournal([]))

    def test_unlinked_settled_trade_without_realised_net_still_blocks_reconciliation(self):
        with self.assertRaisesRegex(BatchJournalReconciliationError, "incomplete"):
            reconcile_batch_journal([batch_trade(journal_id="", profit=None)], FakeJournal([]))

    def test_mismatched_order_id_is_never_overwritten(self):
        journal = FakeJournal([{"id": "j1", "trade": {
            "order_id": "different", "expiry": 2, "stake": 1.0,
        }}])
        with self.assertRaisesRegex(BatchJournalReconciliationError, "maps to different"):
            reconcile_batch_journal([batch_trade()], journal)

    def test_mismatched_settled_result_is_never_overwritten(self):
        journal = FakeJournal([{"id": "j1", "trade": {
            "order_id": "o1", "expiry": 2, "stake": 1.0, "outcome": "LOSS", "net": -1.0,
        }}])
        with self.assertRaisesRegex(BatchJournalReconciliationError, "result conflicts"):
            reconcile_batch_journal([batch_trade()], journal)

    def test_missing_order_id_on_open_trade_blocks_reconciliation(self):
        journal = FakeJournal([{"id": "j1", "trade": None}])
        with self.assertRaisesRegex(BatchJournalReconciliationError, "no broker order ID"):
            reconcile_batch_journal([batch_trade(order_id="", state="open")], journal)

    def test_reserved_trade_requires_a_journal_row_but_needs_no_order_id(self):
        journal = FakeJournal([{"id": "j1", "trade": None}])
        result = reconcile_batch_journal([batch_trade(order_id="", state="reserved", profit=None)], journal)
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["repaired_order_links"], 0)

    def test_duplicate_order_or_journal_ids_block_reconciliation(self):
        journal = FakeJournal([
            {"id": "j1", "trade": {"order_id": "o1", "expiry": 2, "stake": 1.0}},
            {"id": "j2", "trade": {"order_id": "o1", "expiry": 2, "stake": 1.0}},
        ])
        with self.assertRaisesRegex(BatchJournalReconciliationError, "duplicate broker order ID"):
            reconcile_batch_journal([
                batch_trade(state="open", profit=None),
                batch_trade(journal_id="j2", state="open", profit=None),
            ], journal)

    def test_unplaced_reservation_is_ignored(self):
        result = reconcile_batch_journal([batch_trade(journal_id="", order_id="", state="not_placed")],
                                         FakeJournal([]))
        self.assertEqual(result["checked"], 0)


if __name__ == "__main__":
    unittest.main()
