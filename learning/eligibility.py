"""Broker-confirmed strategy eligibility; reporting only, never selects or switches the active strategy."""
import json
import os
from collections import defaultdict

from learning import stats
from trade_stats import breakeven_win_rate, wilson_interval

STRATEGIES = ("B", "M", "E", "F")
MIN_ELIGIBLE_TRADES = 200
MIN_ELIGIBLE_DAYS = 10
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
            "net": round(sum(profits), 2) if trades and len(profits) == len(trades) else None,
            "net_values_complete": len(profits) == len(trades),
            "expectancy": round(sum(profits) / len(trades), 4) if trades and len(profits) == len(trades) else None,
            "profit_factor": (round(gross_win / gross_loss, 4) if gross_loss else ("infinite" if gross_win else None))
                             if len(profits) == len(trades) else None,
            "max_drawdown": round(max_dd, 2) if len(profits) == len(trades) else None}


def _group_summary(trades, key_fn):
    groups = defaultdict(list)
    for trade in trades:
        groups[str(key_fn(trade))].append(trade)
    return {name: _summary(rows) for name, rows in sorted(groups.items())}


def _daily(trades):
    days = defaultdict(lambda: [0.0, 0])
    for trade in trades:
        if trade.get("profit") is None:
            continue
        ts = int(trade.get("signal_ts") or trade.get("ts") or 0)
        day = __import__("time").strftime("%Y-%m-%d", __import__("time").gmtime(ts))
        days[day][0] += float(trade["profit"])
        days[day][1] += 1
    return {day: tuple(values) for day, values in days.items()}


def evaluate_strategy(trades, payout=0.83, criteria=None, duplicate_orders=0, manual_status=None,
                      incumbent_trades=None, is_incumbent=False):
    """Determine eligibility from settled broker P/L, statistical edge and cross-market stability."""
    from learning.criteria import Criteria
    criteria = criteria or Criteria(payout=payout)
    all_rows = [t for t in trades if t.get("result") in ("win", "loss", "draw")]
    # Unlinked broker results are retained in evidence reports but quarantined from
    # eligibility statistics, suspension thresholds, and incumbent comparisons.
    rows = [t for t in all_rows if t.get("link_status") == "linked" and
            bool(t.get("journal_id")) and bool(t.get("order_id"))]
    unlinked_count = len(all_rows) - len(rows)
    total = _summary(rows)
    linked = len(rows)
    journal_mismatches = sum(bool(t.get("journal_result_mismatch")) for t in rows)
    missing_profit = sum(t.get("profit") is None for t in rows)
    incumbent_rows = [t for t in (incumbent_trades or [])
                       if t.get("link_status") == "linked" and bool(t.get("journal_id")) and bool(t.get("order_id"))]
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
    daily = _daily(rows)
    days = len(daily)
    data_quality = (bool(all_rows) and unlinked_count == 0 and not journal_mismatches and not missing_profit and not duplicate_orders)
    no_trade_delta, no_trade_p, no_trade_lo, no_trade_hi = stats.day_block_bootstrap_delta(daily, {})
    incumbent_comparison = None
    if is_incumbent:
        incumbent_comparison = {"status": "incumbent", "common_days": days, "delta_expectancy": 0.0}
    elif incumbent_trades is not None:
        incumbent_daily = _daily(incumbent_rows)
        common_days = sorted(set(daily) & set(incumbent_daily))
        if len(common_days) >= 5:
            delta, p_value, lo, hi = stats.day_block_bootstrap_delta(
                {d: daily[d] for d in common_days}, {d: incumbent_daily[d] for d in common_days},
                resamples=2000, seed=43)
            incumbent_comparison = {"status": "comparable", "common_days": len(common_days),
                                    "delta_expectancy": round(delta, 4), "p_value": round(p_value, 5),
                                    "ci95": [round(lo, 4), round(hi, 4)]}
        else:
            incumbent_comparison = {"status": "insufficient_common_days", "common_days": len(common_days)}
    reasons = []
    if manual_status == "retired":
        status = "retired"
        reasons = ["retired by explicit owner decision"]
    elif total["n"] >= criteria.min_trades_failing and (
            (total["expectancy"] is not None and total["expectancy"] <= criteria.failing_expectancy) or
            (criteria.failing_wilson_high_below_breakeven and total["wilson_high"] < be) or
            (total["max_drawdown"] is not None and total["max_drawdown"] > criteria.max_drawdown_units * 2)):
        status = "suspended"
        reasons = ["broker-confirmed results meet a failure threshold; owner review required before reuse"]
    else:
        comparison_ok = (is_incumbent or (incumbent_comparison is not None and
                           incumbent_comparison.get("status") == "comparable" and
                           incumbent_comparison["ci95"][0] > -0.03))
        eligible = (total["n"] >= MIN_ELIGIBLE_TRADES and days >= MIN_ELIGIBLE_DAYS and data_quality and stable_groups and
                    total["expectancy"] is not None and total["expectancy"] >= criteria.min_expectancy and
                    total["profit_factor"] is not None and (total["profit_factor"] == "infinite" or total["profit_factor"] >= criteria.min_profit_factor) and
                    total["wilson_low"] > be and total["max_drawdown"] is not None and total["max_drawdown"] <= criteria.max_drawdown_units and
                    no_trade_lo > 0 and no_trade_p < 0.05 and comparison_ok)
        if eligible:
            status = "eligible"
            reasons = ["broker evidence, sample size, multi-day coverage, positive net expectancy versus no-trade, confidence, drawdown, stability and incumbent-comparison gates passed; owner review still required"]
        elif total["n"] or unlinked_count:
            status = "forward_testing"
            if unlinked_count:
                reasons.append(f"{unlinked_count} unlinked broker trades quarantined from eligibility statistics")
            if total["n"] < MIN_ELIGIBLE_TRADES:
                reasons.append(f"{total['n']} settled trades; need at least {MIN_ELIGIBLE_TRADES}")
            if days < MIN_ELIGIBLE_DAYS:
                reasons.append(f"only {days} active trade days; need at least {MIN_ELIGIBLE_DAYS}")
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
            if total["max_drawdown"] is not None and total["max_drawdown"] > criteria.max_drawdown_units:
                reasons.append("drawdown exceeds the eligibility threshold")
            if no_trade_lo <= 0 or no_trade_p >= 0.05:
                reasons.append("net expectancy has not cleared the no-trade baseline with statistical confidence")
            if not comparison_ok:
                reasons.append("insufficient or inconclusive same-day comparison with the incumbent")
        else:
            status = "research_only"
            reasons = ["no settled broker-confirmed trades"]
    return {"status": status, "reasons": reasons, "summary": total,
            "data_quality": {"linked": linked, "total": len(all_rows), "unlinked_quarantined": unlinked_count, "link_coverage": linked / len(all_rows) if all_rows else 0.0,
                             "journal_result_mismatches": journal_mismatches, "missing_realised_net": missing_profit,
                             "duplicate_orders": duplicate_orders},
            "stability": {"assets": assets, "sessions_utc": sessions, "regimes": regimes,
                          "qualifying_asset_groups": len(qualifying_assets),
                          "qualifying_session_groups": len(qualifying_sessions),
                          "qualifying_regime_groups": len(qualifying_regimes), "active_trade_days": days,
                          "stable": stable_groups},
            "no_trade_baseline": {"expectancy": 0.0, "delta_expectancy": round(no_trade_delta, 4),
                                  "p_value": round(no_trade_p, 5), "ci95": [round(no_trade_lo, 4), round(no_trade_hi, 4)]},
            "incumbent_comparison": incumbent_comparison, "no_trade_baseline_expectancy": 0.0}


def build_eligibility_report(batches, journal_rows, active_strategy="", criteria=None, manual_statuses=None):
    from learning.broker_evidence import build_executed_evidence
    closed_batches = [b for b in (batches or []) if b.get("status") == "closed"]
    evidence = build_executed_evidence(closed_batches, journal_rows)
    criteria = criteria or __import__("learning.criteria", fromlist=["Criteria"]).Criteria()
    strategies = {}
    active = str(active_strategy or "").upper()
    incumbent_rows = [t for t in evidence["trades"] if t["strategy"] == active]
    for strategy in STRATEGIES:
        trades = [t for t in evidence["trades"] if t["strategy"] == strategy]
        manual = (manual_statuses or {}).get(strategy)
        item = evaluate_strategy(trades, criteria=criteria,
                                 duplicate_orders=len(evidence["duplicate_orders"]), manual_status=manual,
                                 incumbent_trades=incumbent_rows if active and strategy != active else None,
                                 is_incumbent=(strategy == active))
        item["comparison_to_no_trade_expectancy"] = item["summary"]["expectancy"]
        item["active_strategy"] = strategy == str(active_strategy or "").upper()
        comparison = item.get("incumbent_comparison") or {}
        item["comparison_to_incumbent_expectancy_delta"] = (
            comparison.get("delta_expectancy") if comparison.get("status") == "comparable" else
            0.0 if comparison.get("status") == "incumbent" else None)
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
