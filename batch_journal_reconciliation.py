"""Reconcile restored signal-journal order links against authoritative batch state."""
from math import isfinite


class BatchJournalReconciliationError(RuntimeError):
    """The restored journal and batch ledger disagree; AUTO must remain blocked."""


SETTLED = {"won": "WIN", "lost": "LOSS", "draw": "DRAW"}


def reconcile_batch_journal(batch_trades, journal):
    """Repair missing journal mappings from batch state; reject missing or conflicting evidence.

    Batch state is authoritative for accepted broker order IDs and settled net P/L.
    Journal context is never allowed to overwrite a different broker order/result.
    """
    repaired_links = repaired_results = checked = unlinked_settled = 0
    seen_orders, seen_journals = set(), set()

    def validate_unlinked_settlement(trade, order_id):
        if not order_id:
            raise BatchJournalReconciliationError("settled batch trade has no broker order ID")
        try:
            stake = float(trade.get("stake"))
            expiry = int(trade.get("expiry") or 0)
            profit = float(trade.get("profit"))
        except (TypeError, ValueError):
            raise BatchJournalReconciliationError(
                f"settled batch trade {order_id} has incomplete stake, expiry, or realised net P/L"
            )
        if not isfinite(stake) or stake <= 0 or expiry <= 0 or not isfinite(profit):
            raise BatchJournalReconciliationError(
                f"settled batch trade {order_id} has invalid stake, expiry, or realised net P/L"
            )
    for batch_trade in batch_trades or []:
        state = str(batch_trade.get("state") or "").lower()
        if state == "not_placed":
            continue
        journal_id = str(batch_trade.get("journal_id") or "")
        order_id = str(batch_trade.get("order_id") or "")
        if order_id and order_id in seen_orders:
            raise BatchJournalReconciliationError(f"duplicate broker order ID {order_id} in active batch state")
        if journal_id and journal_id in seen_journals:
            raise BatchJournalReconciliationError(f"journal ID {journal_id} is assigned to more than one batch trade")
        if order_id:
            seen_orders.add(order_id)
        if journal_id:
            seen_journals.add(journal_id)
        if not journal_id:
            if state in SETTLED:
                # A settled broker result with complete order/P&L evidence is safe to
                # retain for execution accounting. It remains unlinked and is excluded
                # from learning/promotion; an open trade without a journal must block.
                validate_unlinked_settlement(batch_trade, order_id)
                unlinked_settled += 1
                checked += 1
                continue
            raise BatchJournalReconciliationError(
                f"batch trade {batch_trade.get('key') or batch_trade.get('order_id') or '?'} has no journal ID"
            )
        row = journal.get_row(journal_id)
        if row is None:
            if state in SETTLED:
                validate_unlinked_settlement(batch_trade, order_id)
                unlinked_settled += 1
                checked += 1
                continue
            raise BatchJournalReconciliationError(f"journal row {journal_id} is missing from restored shards")
        journal_trade = row.get("trade") or {}
        if not order_id:
            if journal_trade.get("order_id"):
                raise BatchJournalReconciliationError(
                    f"journal row {journal_id} has order {journal_trade['order_id']} but batch has no order ID"
                )
            if journal_trade.get("outcome") or journal_trade.get("net") is not None:
                raise BatchJournalReconciliationError(f"journal row {journal_id} is settled but batch has no broker order ID")
            if state in ("open", "won", "lost", "draw"):
                raise BatchJournalReconciliationError(f"batch {state} trade {journal_id} has no broker order ID")
            checked += 1
            continue
        existing_id = str(journal_trade.get("order_id") or "")
        if existing_id and existing_id != order_id:
            raise BatchJournalReconciliationError(
                f"journal row {journal_id} maps to {existing_id}, but batch maps to {order_id}"
            )
        expiry = int(batch_trade.get("expiry") or 0)
        stake = float(batch_trade.get("stake") or 0)
        if not isfinite(stake) or stake <= 0 or expiry <= 0:
            raise BatchJournalReconciliationError(f"batch trade {order_id} has invalid stake or expiry")
        if not existing_id:
            journal.mark_traded(journal_id, order_id, expiry, stake)
            repaired_links += 1
            journal_trade = row.get("trade") or {}
        if int(journal_trade.get("expiry") or 0) != expiry:
            raise BatchJournalReconciliationError(f"journal expiry conflicts with batch trade {order_id}")
        try:
            journal_stake = float(journal_trade.get("stake"))
        except (TypeError, ValueError):
            journal_stake = 0.0
        if not isfinite(journal_stake) or abs(journal_stake - stake) > 0.01:
            raise BatchJournalReconciliationError(f"journal stake conflicts with batch trade {order_id}")
        if state in SETTLED:
            expected_outcome = SETTLED[state]
            profit = batch_trade.get("profit")
            try:
                profit = float(profit)
            except (TypeError, ValueError):
                raise BatchJournalReconciliationError(f"settled batch trade {order_id} has no realised net P/L")
            if not isfinite(profit):
                raise BatchJournalReconciliationError(f"settled batch trade {order_id} has non-finite realised net P/L")
            existing_outcome = str(journal_trade.get("outcome") or "").upper()
            existing_net = journal_trade.get("net")
            if existing_outcome and existing_outcome != expected_outcome:
                raise BatchJournalReconciliationError(f"journal result conflicts with batch result for {order_id}")
            if existing_net is not None:
                try:
                    net_matches = abs(float(existing_net) - profit) <= 0.01
                except (TypeError, ValueError):
                    net_matches = False
                if not net_matches:
                    raise BatchJournalReconciliationError(f"journal net P/L conflicts with batch result for {order_id}")
            if not existing_outcome or existing_net is None:
                journal.record_trade_result(order_id, expected_outcome, profit)
                repaired_trade = row.get("trade") or {}
                try:
                    repaired_net = float(repaired_trade.get("net"))
                except (TypeError, ValueError):
                    repaired_net = float("nan")
                if (str(repaired_trade.get("order_id") or "") != order_id
                        or str(repaired_trade.get("outcome") or "").upper() != expected_outcome
                        or not isfinite(repaired_net) or abs(repaired_net - profit) > 0.01):
                    raise BatchJournalReconciliationError(f"journal result repair did not persist for {order_id}")
                repaired_results += 1
        elif state == "open" and (journal_trade.get("outcome") or journal_trade.get("net") is not None):
            raise BatchJournalReconciliationError(f"open batch trade {order_id} is already marked settled in the journal")
        checked += 1
    return {"checked": checked, "repaired_order_links": repaired_links,
            "repaired_results": repaired_results, "unlinked_settled": unlinked_settled}
