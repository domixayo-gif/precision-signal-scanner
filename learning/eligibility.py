"""Broker-confirmed strategy eligibility; reporting only, never selects or switches the active strategy."""
import json
import os
from collections import defaultdict

from trade_stats import breakeven_win_rate, wilson_interval

STRATEGIES = ("B", "M", "E", "F")
MIN_ELIGIBLE_TRADES = 200
MIN_GROUP_TRADES = 30
MIN_ASSETS = 3
MIN_SESSIONS = 2
MIN_REGIMES = 2


def _session(hour):
    start = (int(hour) // 6) * 6
    return f"{start:02d}-{start + 6:02d} UTC"


def _summary(trades):
    wins = sum(t.get("result") == "win" for t in trades)
    losses = sum(t.get("result") == "loss" for t in trades)
    draws = sum(t.get("result") == "draw" for t in trades)
    profits = [float(t["profit"]) for t in trades if t.get("profit") is not None]
    equity = peak = max_dd = gross_win = gross_loss = 0.0
    for trade in sorted(trades, key=lambda x: (x.get("signal_ts", 0), x.get("order_id", ""))):
        profit = float(trade.get("profit") or 0.0)
        equity += profit
        gross_win += max(0.0, profit)
        gross_loss += max(0.0, -profit)
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    decided = wins + losses
    lo, hi = wilson_interval(wins, decided)
    return {"n": len(trades), "wins": wins, "losses": losses, "draws": draws,
            "win_rate": wins / decided if decided else None, "wilson_low": lo, "wilson_high": hi,
            "net": round(sum(profits), 2) if profits else None,
            "net_values_complete": len(profits) == len(trades),
            "expectancy": round(sum(profits) / len(trades), 4) if trades and len(profits) == len(trades) else None,
            "profit_factor": round(gross_win / gross_loss, 4) if gross_loss else (None if not gross_win else "infinite"),
            "max_drawdown": round(max_dd, 2)}


def _group_summary(trades, key_fn):
    groups = defaultdict(list)
    for trade in trades:
        groups[str(key_fn(trade))].append(trade)
    return {name: _summary(rows) for name, rows in sorted(groups.items())}


def evaluate_strategy(trades, payout=0.83, criteria=None, duplicate_orders=0, manual_status=None):
    """Determine eligibility from settled broker P/L plus cross-asset/session/regime stability."""
    from learning.criteria import Criteria
    criteria = criteria or Criteria(payout=payout)
    rows = [t for t in trades if t.get("result") in ("win", "loss", "draw")]
    total = _summary(rows)
    linked = sum(t.get("link_status") == "linked" and bool(t.get("journal_id")) for t in rows)
    journal_mismatches = sum(bool(t.get("journal_result_mismatch")) for t in rows)
    missing_profit = sum(t.get("profit") is None for t in rows)
    assets = _group_summary(rows, lambda t: t.get("asset") or "unknown")
    sessions = _group_summary(rows, lambda t: _session(t.get("hour", 0)))
    regimes = _group_summary(rows, lambda t: t.get("regime") or "unknown")
    qualifying_assets = [v for v in assets.values() if v["n"] >= MIN_GROUP_TRADES]
    qualifying_sessions = [v for v in sessions.values() if v["n"] >= MIN_GROUP_TRADES]
    qualifying_regimes = [v for v in regimes.values() if v["n"] >= MIN_GROUP_TRADES]
    stable_groups = (len(qualifying_assets) >= MIN_ASSETS and len(qualifying_sessions) >= MIN_SESSIONS and
                     len(qualifying_regimes) >= MIN_REGIMES and
                     all(v["expectancy"] is not None and v["expectancy"] > 0
                         for group in (qualifying_assets, qualifying_sessions, qualifying_regimes) for v in group))
    be = breakeven_win_rate(criteria.payout)
    data_quality = (bool(rows) and linked == len(rows) and not journal_mismatches and not missing_profit and not duplicate_orders)
    if manual_status == "retired":
        status = "retired"
        reasons = ["retired by explicit owner decision"]
    elif total["n"] >= criteria.min_trades_failing and (
            (total["expectancy"] is not None and total["expectancy"] <= criteria.failing_expectancy) or
            (criteria.failing_wilson_high_below_breakeven and total["wilson_high"] < be) or
            total["max_drawdown"] > criteria.max_drawdown_units * 2):
        status = "suspended"
        reasons = ["broker-confirmed results meet a failure threshold; owner review required before reuse"]
    elif (total["n"] >= MIN_ELIGIBLE_TRADES and data_quality and stable_groups and
          total["expectancy"] is not None and total["expectancy"] >= criteria.min_expectancy and
          total["profit_factor"] is not None and (total["profit_factor"] == "infinite" or total["profit_factor"] >= criteria.min_profit_factor) and
          total["wilson_low"] > be and total["max_drawdown"] <= criteria.max_drawdown_units):
        status = "eligible"
        reasons = ["all broker-evidence, sample-size, expectancy, profit-factor, confidence, drawdown and stability gates passed"]
    elif total["n"]:
        status = "forward_testing"
        reasons = []
        if total["n"] < MIN_ELIGIBLE_TRADES:
            reasons.append(f"{total['n']} settled trades; need at least {MIN_ELIGIBLE_TRADES}")
        if not data_quality:
            reasons.append("broker/journal link or realised-net data quality is incomplete")
        if not stable_groups:
            reasons.append("not yet stable across enough assets, UTC sessions and market regimes")
        if total["expectancy"] is None or total["expectancy"] < criteria.min_expectancy:
            reasons.append("realised net expectancy has not reached the required threshold")
        if total["profit_factor"] in (None, "infinite") or (isinstance(total["profit_factor"], (int, float)) and total["profit_factor"] < criteria.min_profit_factor):
            reasons.append("profit factor has not reached the required threshold")
        if total["wilson_low"] <= be:
            reasons.append("win-rate confidence lower bound has not cleared break-even")
        if total["max_drawdown"] > criteria.max_drawdown_units:
            reasons.append("drawdown exceeds the eligibility threshold")
    else:
        status = "research_only"
        reasons = ["no settled broker-confirmed trades"]
    return {"status": status, "reasons": reasons, "summary": total,
            "data_quality": {"linked": linked, "total": len(rows), "link_coverage": linked / len(rows) if rows else 0.0,
                             "journal_result_mismatches": journal_mismatches, "missing_realised_net": missing_profit,
                             "duplicate_orders": duplicate_orders},
            "stability": {"assets": assets, "sessions_utc": sessions, "regimes": regimes,
                          "qualifying_asset_groups": len(qualifying_assets),
                          "qualifying_session_groups": len(qualifying_sessions),
                          "qualifying_regime_groups": len(qualifying_regimes), "stable": stable_groups},
            "no_trade_baseline_expectancy": 0.0}


def build_eligibility_report(batches, journal_rows, active_strategy="", criteria=None, manual_statuses=None):
    from learning.broker_evidence import build_executed_evidence
    evidence = build_executed_evidence(batches, journal_rows)
    criteria = criteria or __import__("learning.criteria", fromlist=["Criteria"]).Criteria()
    strategies = {}
    for strategy in STRATEGIES:
        trades = [t for t in evidence["trades"] if t["strategy"] == strategy]
        manual = (manual_statuses or {}).get(strategy)
        item = evaluate_strategy(trades, criteria=criteria,
                                 duplicate_orders=len(evidence["duplicate_orders"]), manual_status=manual)
        item["comparison_to_no_trade_expectancy"] = item["summary"]["expectancy"]
        item["active_strategy"] = strategy == str(active_strategy or "").upper()
        if active_strategy and strategy == str(active_strategy).upper():
            item["comparison_to_incumbent_expectancy_delta"] = 0.0
        elif active_strategy:
            incumbent = next((t for t in evidence["trades"] if t["strategy"] == str(active_strategy).upper()), None)
            if incumbent is None:
                item["comparison_to_incumbent_expectancy_delta"] = None
            else:
                incumbent_rows = [t for t in evidence["trades"] if t["strategy"] == str(active_strategy).upper()]
                incumbent_summary = _summary(incumbent_rows)
                item["comparison_to_incumbent_expectancy_delta"] = (
                    None if item["summary"]["expectancy"] is None or incumbent_summary["expectancy"] is None
                    else round(item["summary"]["expectancy"] - incumbent_summary["expectancy"], 4))
        else:
            item["comparison_to_incumbent_expectancy_delta"] = None
        strategies[strategy] = item
    return {"schema": 1, "active_strategy": str(active_strategy or "").upper() or None,
            "selection_changed": False, "note": "Eligibility is advisory only. No strategy or AUTO setting is changed automatically.",
            "duplicate_orders": evidence["duplicate_orders"], "strategies": strategies}


def load_active_strategy(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = str(json.load(handle).get("strategy", "")).upper()
        return value if value in STRATEGIES else ""
    except (OSError, ValueError, AttributeError):
        return ""
