"""Broker-confirmed trade evidence and reconciliation with the signal journal.

The batch archive is authoritative for whether an order won, lost, or drew and for its
realised net profit. The signal journal supplies context only; its shadow result is
never allowed to overwrite a broker result.
"""
from datetime import datetime, timezone
import math

SETTLED_STATES = {"won": "win", "lost": "loss", "draw": "draw"}
JOURNAL_STATES = {"WIN": "win", "LOSS": "loss", "DRAW": "draw"}


def _timestamp(value, fallback=0):
    if not value:
        return int(fallback or 0)
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError, OverflowError):
        return int(fallback or 0)


def _actual_summary(trades):
    wins = sum(t["result"] == "win" for t in trades)
    losses = sum(t["result"] == "loss" for t in trades)
    draws = sum(t["result"] == "draw" for t in trades)
    decided = wins + losses
    profits = [float(t["profit"]) for t in trades if t.get("profit") is not None]
    equity = peak = max_dd = gross_win = gross_loss = 0.0
    for t in sorted(trades, key=lambda x: (x.get("ts", 0), x.get("order_id", ""))):
        p = float(t.get("profit") or 0.0)
        equity += p
        gross_win += max(0.0, p)
        gross_loss += abs(min(0.0, p))
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return {
        "n": len(trades), "wins": wins, "losses": losses, "draws": draws,
        "win_rate": round(wins / decided, 4) if decided else None,
        "net": round(sum(profits), 2) if len(profits) == len(trades) else None,
        "expectancy": round(sum(profits) / len(trades), 4) if trades and len(profits) == len(trades) else None,
        "profit_factor": round(gross_win / gross_loss, 3) if len(profits) == len(trades) and gross_loss else None,
        "max_drawdown": round(max_dd, 2) if len(profits) == len(trades) else None,
        "profit_values_complete": len(profits) == len(trades),
    }


def build_executed_evidence(batches, journal_rows):
    """Build deduplicated actual trades and reconcile them with signal-journal rows."""
    journal = {str(r.get("id")): r for r in (journal_rows or []) if r.get("id")}
    seen_orders = {}
    trades = []
    duplicate_orders = []
    for batch in sorted(batches or [], key=lambda b: int(b.get("batch", 0))):
        for raw in batch.get("trades", []):
            state = str(raw.get("state", "")).lower()
            if state not in SETTLED_STATES:
                continue
            order_id = str(raw.get("order_id") or "")
            # Only a real broker order ID is a deduplication key. Missing IDs are
            # retained as separate unverified records rather than collapsing to "".
            if order_id and order_id in seen_orders:
                prior = seen_orders[order_id]
                conflict_fields = ("state", "profit", "stake", "strategy", "asset", "direction", "expiry", "journal_id")
                first_trade = prior["trade"]
                conflict = any(str(first_trade.get(key)) != str(raw.get(key)) for key in conflict_fields)
                duplicate_orders.append({
                    "order_id": order_id, "first_batch": prior["batch"],
                    "duplicate_batch": batch.get("batch"), "conflict": conflict,
                    "first_record": {key: first_trade.get(key) for key in conflict_fields},
                    "duplicate_record": {key: raw.get(key) for key in conflict_fields},
                })
                continue
            if order_id:
                seen_orders[order_id] = {"batch": batch.get("batch"), "trade": dict(raw)}
            jid = str(raw.get("journal_id") or "")
            row = journal.get(jid) if jid else None
            journal_trade = (row or {}).get("trade") or {}
            journal_order_id = str(journal_trade.get("order_id") or "")
            broker_order_id_present = bool(order_id)
            journal_order_id_present = bool(journal_order_id) if row is not None else None
            order_id_match = (order_id == journal_order_id) if broker_order_id_present and journal_order_id_present else None
            if not jid:
                link_status = "missing_journal_id"
            elif row is None:
                link_status = "journal_row_missing"
            elif not order_id:
                link_status = "order_id_missing"
            elif not journal_trade.get("order_id"):
                link_status = "journal_order_id_missing"
            elif str(journal_trade["order_id"]) != order_id:
                link_status = "order_id_mismatch"
            else:
                link_status = "linked"
            if link_status != "linked":
                # Never attach unverified journal context to a broker result.
                row = None
                journal_trade = {}
            actual = SETTLED_STATES[state]
            recorded = JOURNAL_STATES.get(str(journal_trade.get("outcome") or "").upper())
            journal_mismatch = bool(recorded and recorded != actual)
            expiry = int(raw.get("expiry") or (journal_trade.get("expiry") if journal_trade else 0) or 0)
            shadow = ((row or {}).get("shadow") or {}).get(str(expiry))
            shadow_mismatch = bool(shadow in ("win", "loss", "draw") and shadow != actual)
            ts = _timestamp(raw.get("settled_at"), _timestamp(raw.get("reserved_at"), (row or {}).get("ts", 0)))
            signal_ts = int((row or {}).get("ts") or ts)
            hour = datetime.fromtimestamp(signal_ts, timezone.utc).hour if signal_ts else raw.get("hour")
            profit = raw.get("profit")
            try:
                profit = float(profit) if profit is not None else None
                if profit is not None and not math.isfinite(profit):
                    profit = None
            except (TypeError, ValueError):
                profit = None
            stake = raw.get("stake")
            try:
                stake = float(stake) if stake is not None else None
                if stake is not None and (not math.isfinite(stake) or stake <= 0):
                    stake = None
            except (TypeError, ValueError):
                stake = None
            trades.append({
                "batch": batch.get("batch"), "order_id": order_id, "journal_id": jid,
                "strategy": str(raw.get("strategy") or (row or {}).get("strategy") or "").upper(),
                "asset": str(raw.get("asset") or (row or {}).get("asset") or ""),
                "direction": str(raw.get("direction") or (row or {}).get("direction") or "").lower(),
                "regime": str(raw.get("regime") or (row or {}).get("regime") or ""),
                "hour": hour, "expiry": expiry, "state": state, "result": actual,
                "stake": stake, "profit": profit, "ts": ts, "signal_ts": signal_ts,
                "broker_order_id_present": broker_order_id_present,
                "journal_order_id_present": journal_order_id_present,
                "order_id_match": order_id_match,
                "conditions": (row or {}).get("conditions") or {},
                "link_status": link_status, "journal_result": recorded,
                "journal_result_mismatch": journal_mismatch,
                "shadow_result": shadow, "shadow_result_mismatch": shadow_mismatch,
            })
    by_strategy = {}
    for strategy in sorted({t["strategy"] for t in trades if t["strategy"]}):
        mine = [t for t in trades if t["strategy"] == strategy]
        linked = [t for t in mine if t["link_status"] == "linked"]
        with_journal_result = [t for t in linked if t["journal_result"]]
        with_shadow = [t for t in linked if t["shadow_result"] in ("win", "loss", "draw")]
        by_strategy[strategy] = {
            "summary": _actual_summary(mine),
            "journal_linked": len(linked),
            "journal_missing": sum(t["link_status"] in ("missing_journal_id", "journal_row_missing") for t in mine),
            "journal_link_errors": sum(t["link_status"] == "order_id_mismatch" for t in mine),
            "journal_result_compared": len(with_journal_result),
            "journal_result_mismatches": sum(t["journal_result_mismatch"] for t in with_journal_result),
            "shadow_compared": len(with_shadow),
            "shadow_mismatches": sum(t["shadow_result_mismatch"] for t in with_shadow),
        }
    return {"trades": trades, "by_strategy": by_strategy, "duplicate_orders": duplicate_orders}


def summarize_actual(trades):
    """Public wrapper for exact broker-net performance statistics."""
    return _actual_summary(trades)
