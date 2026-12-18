"""Authoritative, freshness-labelled broker and scanner observability reports."""
from collections import defaultdict
from datetime import datetime, timezone
import json


DIMENSIONS = ("strategy", "asset", "market_type", "direction", "hour_utc", "regime", "expiry_minutes")


def _market_type(trade):
    return "OTC" if str(trade.get("asset") or "").upper().endswith("-OTC") else "REGULAR"


def _daily_key(timestamp):
    try:
        return datetime.fromtimestamp(int(timestamp or 0), timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError, OSError):
        return "unknown"


def _summary(trades):
    from learning.broker_evidence import summarize_actual
    out = summarize_actual(trades)
    stakes = [float(t["stake"]) for t in trades if t.get("stake") is not None]
    stakes_complete = len(stakes) == len(trades) and all(value > 0 for value in stakes)
    profits_complete = bool(out.get("profit_values_complete"))
    wins = [float(t["profit"]) for t in trades if t.get("result") == "win" and t.get("profit") is not None]
    losses = [float(t["profit"]) for t in trades if t.get("result") == "loss" and t.get("profit") is not None]
    out.update({
        "avg_stake": round(sum(stakes) / len(stakes), 4) if stakes_complete and stakes else None,
        "stake_values_complete": stakes_complete,
        "realised_net_per_stake": round(out["net"] / sum(stakes), 4) if stakes_complete and stakes and out["net"] is not None and sum(stakes) else None,
        "avg_win_net": round(sum(wins) / len(wins), 4) if profits_complete and wins else None,
        "avg_loss_net": round(sum(losses) / len(losses), 4) if profits_complete and losses else None,
        "active_days": len({_daily_key(t.get("signal_ts") or t.get("ts")) for t in trades}),
    })
    return out


def _breakdown(trades, dimension):
    groups = defaultdict(list)
    for trade in trades:
        value = _market_type(trade) if dimension == "market_type" else (
            trade.get("hour") if dimension == "hour_utc" else trade.get("expiry") if dimension == "expiry_minutes"
            else trade.get(dimension))
        groups[str(value if value not in (None, "") else "unknown")].append(trade)
    return {key: _summary(rows) for key, rows in sorted(groups.items())}


def _status_freshness(status, now, stale_after_minutes):
    if not isinstance(status, dict):
        return {"availability": "unavailable", "freshness": "unknown", "reason": "no readable scanner status snapshot"}
    raw = status.get("updated_utc")
    try:
        stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = max(0.0, (now - stamp.astimezone(timezone.utc)).total_seconds() / 60.0)
        freshness = "fresh" if age <= stale_after_minutes else "stale"
        return {"availability": "available", "freshness": freshness, "updated_utc": raw,
                "age_minutes": round(age, 1), "stale_after_minutes": stale_after_minutes,
                "reason": "" if freshness == "fresh" else "snapshot is too old to describe the current running process"}
    except (TypeError, ValueError, OverflowError):
        return {"availability": "available", "freshness": "unknown", "updated_utc": raw,
                "reason": "status timestamp is missing or invalid"}


def build_observability_report(batches, journal_rows, status=None, now=None, stale_after_minutes=15, scan_decisions=None):
    """Use closed broker batch archives as the source of truth; status is shown only with freshness."""
    from learning.broker_evidence import build_executed_evidence
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    closed = [b for b in (batches or []) if b.get("status") == "closed"]
    evidence = build_executed_evidence(closed, journal_rows)
    trades = evidence["trades"]
    linked = [t for t in trades if t.get("link_status") == "linked"]
    quality = {
        "settled_broker_trades": len(trades),
        "journal_linked": len(linked),
        "journal_link_coverage": round(len(linked) / len(trades), 4) if trades else 0.0,
        "missing_journal_id": sum(t.get("link_status") == "missing_journal_id" for t in trades),
        "journal_row_missing": sum(t.get("link_status") == "journal_row_missing" for t in trades),
        "missing_broker_order_id": sum(t.get("link_status") == "order_id_missing" for t in trades),
        "missing_journal_order_id": sum(t.get("link_status") == "journal_order_id_missing" for t in trades),
        "order_id_mismatch": sum(t.get("link_status") == "order_id_mismatch" for t in trades),
        "journal_result_mismatches": sum(bool(t.get("journal_result_mismatch")) for t in trades),
        "shadow_result_mismatches": sum(bool(t.get("shadow_result_mismatch")) for t in trades),
        "missing_realised_net": sum(t.get("profit") is None for t in trades),
        "missing_or_invalid_stake": sum(t.get("stake") is None for t in trades),
        "duplicate_order_ids": len(evidence["duplicate_orders"]),
    }
    safe_status = None
    if isinstance(status, dict):
        safe_status = {
            "account": status.get("account"),
            "practice_verified_by_broker": status.get("practice_verified_by_broker"),
            "order_execution": status.get("order_execution"),
            "strategy": status.get("strategy"),
            "auto_mode": status.get("auto_mode"),
            "auto_stop_reason": status.get("auto_stop_reason"),
            "batch": status.get("batch"),
            "orders": status.get("orders"),
            "last_scan": status.get("last_scan"),
        }
    decision_rows = list(scan_decisions or [])
    decision_status = defaultdict(int)
    decision_strategies = defaultdict(int)
    rejection_reasons = defaultdict(int)
    for decision in decision_rows:
        decision_status[str(decision.get("status") or "unknown")] += 1
        decision_strategies[str(decision.get("strategy") or "unknown")] += 1
        if str(decision.get("status") or "").lower() == "rejected":
            rejection_reasons[str(decision.get("reason") or "unspecified")] += 1
    decision_history = {
        "total": len(decision_rows),
        "analysis_limit": 50000,
        "by_status": dict(sorted(decision_status.items())),
        "by_strategy": dict(sorted(decision_strategies.items())),
        "top_rejection_reasons": dict(sorted(rejection_reasons.items(), key=lambda item: (-item[1], item[0]))[:20]),
        "recent": sorted(decision_rows, key=lambda d: int(d.get("ts") or 0))[-100:],
    }
    return {
        "schema": 1,
        "source": "settled trades from closed bot-state batch archives; status snapshot is separate and freshness-labelled",
        "broker_confirmed": _summary(trades),
        "by_strategy": {strategy: _summary([t for t in trades if t.get("strategy") == strategy])
                        for strategy in sorted({t.get("strategy") for t in trades if t.get("strategy")})},
        "breakdowns": {dimension: _breakdown(trades, dimension) for dimension in DIMENSIONS},
        "data_quality": quality,
        "scan_decision_history": decision_history,
        "duplicate_orders": evidence["duplicate_orders"],
        "status_freshness": _status_freshness(status, now, stale_after_minutes),
        "last_known_status": safe_status,
        "warning": "A stale status snapshot is historical only. It must not be treated as the current scanner state.",
    }


def load_status(path):
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None
