"""Loss review for the strategy that is ACTUALLY trading (B, M or F), triggered by a closed batch.

Pipeline (every step is recorded in the hash-chained ledger):
  1. read the closed batch (batches/batch-NNNN.json written by the scanner) and decide WHICH strategy traded;
     a signal-only strategy (none today) is refused outright;
  2. analyse the executed trades and the strategy's whole signal journal for recurring loss concentrations
     (hour, asset, market regime, direction);
  3. generate one-element hypotheses ("block hour 14", "block asset X", ...) from the TRAINING part of the journal only;
  4. backtest each on the later, unseen part of the journal (chronological split, 3 folds, day-block bootstrap, trade retention,
     drawdown) against the same strategy's unfiltered signals;
  5. a candidate that passes is only `backtest_validated`; it is PROMOTED only after a forward test on signals that arrived
     after validation using settled broker-confirmed PRACTICE trades from closed batch archives, with complete journal links, enough trades and days;
  6. the promoted overlay is BLOCK-ONLY: it can skip signals (hour/asset/regime/direction) and nothing else. It cannot touch the
     stake, the batch limits, the account, the expiry or the strategy's entry rules.
If anything fails or evidence is thin, the existing strategy is kept unchanged.

Limitations are written into every review: journal signals are capped per hour and are not exposure-limited; historical
candidate research uses shadow outcomes, but forward promotion and rollback require broker-confirmed settled PRACTICE trades
from closed batch archives with a valid signal-journal link. OTC prices are synthetic.
"""
import glob
from datetime import datetime, timezone
import hashlib
import json
import os
import time
from collections import defaultdict

import strategy_overlay
from learning import experiments, stats, eligibility, observability
from learning.criteria import Criteria
from learning.ledger import Ledger
from learning.safety import INVARIANTS, verify_scanner_invariants
from trade_stats import breakeven_win_rate, summarize
from learning.broker_evidence import build_executed_evidence, summarize_actual

SIGNAL_ONLY = ()               # no strategy is signal-only any more; kept so a future one can be refused again
DEFAULT_EXPIRY = {"B": 2, "M": 1, "E": 2, "F": 2}
MIN_STRATEGY_TRADES = 5        # settled trades of a strategy in a batch before it is reviewed at all
MIN_GROUP = 15                 # observations in a group before it can become a hypothesis
MIN_TRAIN_SIGNALS = 150
MAX_HYPOTHESES = 4
MIN_TOTAL_RETENTION = 0.4      # an overlay may never remove more than 60% of the strategy's signals
MIN_REMOVED = 20               # blocked signals needed (out of sample) to judge that the blocked group really loses
FORWARD_MIN_TRADES = 50
FORWARD_MIN_DAYS = 2
RETEST_GROWTH = 1.3
SETTLED_WIN, SETTLED_LOSS, SETTLED_DRAW = "won", "lost", "draw"
LIMITATIONS = ("Journal signals are capped per hour and are not limited by the 3-open/1-per-asset exposure rule.",
               "Outcomes use the broker expiry-timestamp rule on closed candles; OTC prices are broker-synthetic.",
               "Forward promotion/rollback uses broker-confirmed settled PRACTICE batch trades with verified journal links; shadow results are research-only.")


# ---------------------------------------------------------------- loading
def load_batches(directory):
    out = []
    for path in sorted(glob.glob(os.path.join(directory or "", "batch-*.json"))):
        try:
            with open(path, encoding="utf-8") as handle:
                rec = json.load(handle)
            if isinstance(rec, dict) and "trades" in rec:
                out.append(rec)
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda r: int(r.get("batch", 0)))


def load_journal_rows(patterns):
    rows = {}
    for pattern in patterns or []:
        for path in sorted(glob.glob(pattern)):
            try:
                with open(path, encoding="utf-8") as handle:
                    payload = json.load(handle)
                    for row in list(payload.get("rows", [])) + list(payload.get("pending", [])):
                        if row.get("id"):
                            rows[row["id"]] = row
            except (OSError, ValueError, AttributeError):
                continue
    return sorted(rows.values(), key=lambda r: r.get("ts", 0))


def load_journal_decisions(patterns):
    """Load deduplicated persisted scan decisions from local and daily bot-state journal shards."""
    decisions = {}
    for pattern in patterns or []:
        for path in sorted(glob.glob(pattern)):
            try:
                with open(path, encoding="utf-8") as handle:
                    payload = json.load(handle)
                    for decision in payload.get("decisions", []):
                        did = str(decision.get("id") or "")
                        if did:
                            decisions[did] = decision
            except (OSError, ValueError, AttributeError):
                continue
    return sorted(decisions.values(), key=lambda d: (int(d.get("ts") or 0), str(d.get("id") or "")))[-50000:]


def observations(rows, strategy, expiry):
    """Signals of ONE strategy with their measured outcome at its traded expiry."""
    out = []
    for r in rows:
        if str(r.get("strategy", "")).upper() != strategy:
            continue
        res = (r.get("shadow") or {}).get(str(expiry))
        if res not in ("win", "loss", "draw") or r.get("direction") not in ("call", "put"):
            continue
        ts = int(r.get("ts", 0))
        out.append({"id": r["id"], "ts": ts, "day": time.strftime("%Y-%m-%d", time.gmtime(ts)), "hour": time.gmtime(ts).tm_hour,
                    "asset": r.get("asset", ""), "direction": r["direction"], "regime": r.get("regime", ""),
                    "result": res, "conditions": r.get("conditions") or {}})
    return sorted(out, key=lambda o: (o["ts"], o["id"]))


def executed_trades(batches, strategy):
    out = []
    for b in batches:
        for t in b.get("trades", []):
            if str(t.get("strategy", "")).upper() == strategy and t.get("state") in (SETTLED_WIN, SETTLED_LOSS, SETTLED_DRAW):
                out.append({"batch": b.get("batch"), "asset": t.get("asset", ""), "direction": t.get("direction", ""),
                            "regime": t.get("regime", ""), "hour": t.get("hour"), "expiry": t.get("expiry"),
                            "result": {"won": "win", "lost": "loss", "draw": "draw"}[t["state"]], "profit": t.get("profit")})
    return out


# ---------------------------------------------------------------- filters
def blocked_by(obs, filters):
    f = filters or {}
    if obs["asset"] in f.get("blocked_assets", []) or obs["hour"] in f.get("blocked_hours_utc", []):
        return True
    if obs["regime"] in f.get("blocked_regimes", []):
        return True
    return f.get("direction", "both") != "both" and obs["direction"] != f["direction"]


def apply_filters(observations_, filters):
    return [o for o in observations_ if not blocked_by(o, filters)]


def merge_filters(base, param, value):
    out = {"blocked_hours_utc": list(base.get("blocked_hours_utc", [])), "blocked_assets": list(base.get("blocked_assets", [])),
           "blocked_regimes": list(base.get("blocked_regimes", [])), "direction": base.get("direction", "both")}
    if param == "direction":
        out["direction"] = value
    else:
        out[param] = sorted(set(out[param]) | {value})
    return out


def validate_filters(filters):
    """The same shape check the scanner applies when it loads an overlay."""
    parsed = strategy_overlay.parse_overlay({"strategy": "X", "status": "promoted", "version": "v", "filters": filters}, "X")
    return parsed is not None


# ---------------------------------------------------------------- analysis & hypotheses
def _group(obs_list, key):
    groups = defaultdict(list)
    for o in obs_list:
        if o.get(key) not in (None, ""):
            groups[o[key]].append(o["result"])
    return groups


def loss_concentrations(trades, payout):
    """Where broker-confirmed trades lost, ranked by their recorded net P/L."""
    be = breakeven_win_rate(payout)
    out = []
    for dim in ("hour", "asset", "regime", "direction"):
        groups = defaultdict(list)
        for t in trades:
            if t.get(dim) not in (None, ""):
                groups[t[dim]].append(t)
        for value, group in groups.items():
            wins = sum(t["result"] == "win" for t in group)
            losses = sum(t["result"] == "loss" for t in group)
            decided = wins + losses
            if decided == 0:
                continue
            exact = [float(t["profit"]) for t in group if t.get("profit") is not None]
            net = sum(exact) if len(exact) == len(group) else wins * payout - losses
            _, upper = stats.wilson_interval(wins, decided)
            if len(group) >= 3 and wins / decided < be and net < 0:
                out.append({"dimension": dim, "value": value, "n": len(group), "wins": wins, "losses": losses,
                            "net_stakes": round(net, 2),
                            "statistically_clear": len(group) >= MIN_GROUP and upper < be})
    return sorted(out, key=lambda r: r["net_stakes"])[:8]


def generate_hypotheses(train, base_filters, payout, hint_trades=None):
    """One-element 'block X' hypotheses from the TRAINING signals only (the executed losses only break ties)."""
    be = breakeven_win_rate(payout)
    hinted = {(h["dimension"], str(h["value"])) for h in (hint_trades or [])}
    cands = []
    for dim, param, current in (("hour", "blocked_hours_utc", base_filters.get("blocked_hours_utc", [])),
                                ("asset", "blocked_assets", base_filters.get("blocked_assets", [])),
                                ("regime", "blocked_regimes", base_filters.get("blocked_regimes", []))):
        for value, results in _group(train, dim).items():
            if value in current:
                continue
            s = summarize(results, payout)
            if s["n"] >= MIN_GROUP and s["wilson_high"] < be:
                cands.append({"param": param, "value": value, "n_train": s["n"], "train_expectancy": s["expectancy"],
                              "hinted_by_batch": (dim, str(value)) in hinted})
    if base_filters.get("direction", "both") == "both":
        by_dir = {d: summarize(r, payout) for d, r in _group(train, "direction").items()}
        for bad, good in (("call", "put"), ("put", "call")):
            if bad in by_dir and good in by_dir and by_dir[bad]["n"] >= MIN_GROUP * 2 and by_dir[bad]["wilson_high"] < be:
                cands.append({"param": "direction", "value": good, "n_train": by_dir[bad]["n"],
                              "train_expectancy": by_dir[bad]["expectancy"], "hinted_by_batch": False})
    cands.sort(key=lambda c: (not c["hinted_by_batch"], c["train_expectancy"] if c["train_expectancy"] is not None else 0))
    out = []
    for c in cands[:MAX_HYPOTHESES]:
        c["rationale"] = (f"training signals with {c['param']}={c['value']} won too rarely to break even "
                          f"(n={c['n_train']}, expectancy {c['train_expectancy']:+.3f} per $1)"
                          if c["param"] != "direction" else
                          f"training {'PUT' if c['value'] == 'call' else 'CALL'} signals lost clearly (n={c['n_train']}); trade only {c['value'].upper()}")
        out.append(c)
    return out


# ---------------------------------------------------------------- experiments
def removed_group_test(base_obs, cand_obs, payout):
    """Exact one-sided test that the signals the filter would BLOCK win less often than break-even.
    A filter that merely removes unlucky trades from a coin-flip stream does not pass this."""
    kept = {o["id"] for o in cand_obs}
    removed = [o["result"] for o in base_obs if o["id"] not in kept]
    wins = sum(1 for r in removed if r == "win")
    n = wins + sum(1 for r in removed if r == "loss")
    if n <= 0:
        return {"n": 0, "wins": 0, "p_loses": 1.0}
    p_less = 1.0 - stats.binom_p_greater(wins + 1, n, breakeven_win_rate(payout)) if wins < n else 1.0
    return {"n": n, "wins": wins, "p_loses": round(max(0.0, min(1.0, p_less)), 5)}


def _daily(trades, payout):
    days = defaultdict(lambda: [0.0, 0])
    for t in trades:
        days[t["day"]][0] += stats.pnl_of(t["result"], payout)
        days[t["day"]][1] += 1
    return {k: tuple(v) for k, v in days.items()}


def backtest(base_obs, cand_obs, param, criteria, prior_tests, resamples=1500):
    """Same gates as the Z-family experiments: unseen later data, bootstrap, folds, retention, drawdown."""
    stamps = [o["ts"] for o in base_obs]
    span = (min(stamps), max(stamps))
    cut, edges = experiments.split_points(span)
    inf = span[1] + 10 ** 9
    window = lambda ts, a, b: [t for t in ts if a <= t["ts"] < b]
    ob, oc = window(base_obs, cut, inf), window(cand_obs, cut, inf)
    sb, sc = (summarize([t["result"] for t in x], criteria.payout) for x in (ob, oc))
    delta, p_boot, lo_ci, hi_ci = stats.day_block_bootstrap_delta(_daily(oc, criteria.payout), _daily(ob, criteria.payout), resamples, seed=11)
    folds = []
    for k in range(experiments.FOLDS):
        hi = edges[k + 1] if k < experiments.FOLDS - 1 else inf
        fb = summarize([t["result"] for t in window(base_obs, edges[k], hi)], criteria.payout)["expectancy"]
        fc = summarize([t["result"] for t in window(cand_obs, edges[k], hi)], criteria.payout)["expectancy"]
        folds.append(None if fb is None or fc is None else round(fc - fb, 4))
    alpha = max(0.001, experiments.ALPHA / (1 + max(0, prior_tests)))
    retention = sc["n"] / sb["n"] if sb["n"] else 0.0
    total_retention = len(cand_obs) / len(base_obs) if base_obs else 0.0
    gates = {
        "min_oos_trades": {"value": sc["n"], "need": experiments.MIN_OOS_TRADES, "pass": sc["n"] >= experiments.MIN_OOS_TRADES},
        "retains_trades": {"value": round(retention, 3), "need": experiments.MIN_RETENTION, "pass": retention >= experiments.MIN_RETENTION},
        "total_retention": {"value": round(total_retention, 3), "need": MIN_TOTAL_RETENTION, "pass": total_retention >= MIN_TOTAL_RETENTION},
        "oos_expectancy_gain": {"value": round(delta, 4), "need": experiments.MARGIN, "pass": delta >= experiments.MARGIN},
        "bootstrap_p": {"value": round(p_boot, 4), "need_below": round(alpha, 4), "pass": p_boot < alpha, "ci95": [round(lo_ci, 4), round(hi_ci, 4)]},
        "consistent_folds": {"value": folds, "need": 2, "pass": sum(1 for d in folds if d is not None and d > 0) >= 2},
        "drawdown_ok": {"value": sc["max_drawdown"], "need_below": criteria.max_drawdown_units * 2,
                        "pass": sc["max_drawdown"] <= criteria.max_drawdown_units * 2},
    }
    rem = removed_group_test(ob, oc, criteria.payout)
    gates["blocked_group_really_loses"] = {"value": rem["p_loses"], "need_below": round(alpha, 4), "blocked_n": rem["n"],
                                           "blocked_wins": rem["wins"], "need_blocked_n": MIN_REMOVED,
                                           "pass": rem["n"] >= MIN_REMOVED and rem["p_loses"] < alpha}
    failed = [k for k, g in gates.items() if not g["pass"]]
    return {"param": param, "oos_start": cut, "span": list(span), "baseline_oos": sb, "candidate_oos": sc, "gates": gates,
            "oos_delta_expectancy": round(delta, 4), "failed_gates": failed,
            "verdict": "BACKTEST_VALIDATED" if not failed else "REJECTED"}


def _actual_daily(trades):
    days = defaultdict(lambda: [0.0, 0])
    for trade in trades:
        if trade.get("profit") is None:
            continue
        day = time.strftime("%Y-%m-%d", time.gmtime(int(trade.get("signal_ts") or trade.get("ts") or 0)))
        days[day][0] += float(trade["profit"])
        days[day][1] += 1
    return {day: tuple(values) for day, values in days.items()}


def _trade_evidence_fingerprint(trades, invalid_links=(), duplicates=()):
    payload = {
        "trades": sorted((str(t.get("order_id") or ""), str(t.get("journal_id") or ""),
                          int(t.get("signal_ts") or 0), t.get("result"), t.get("profit"),
                          t.get("link_status")) for t in trades),
        "invalid": sorted((str(t.get("order_id") or ""), str(t.get("link_status") or "")) for t in invalid_links),
        "duplicates": sorted(str(t.get("order_id") or "") for t in duplicates),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _forward_trade_rows(batches, rows, strategy, expiry, since_ts):
    evidence = build_executed_evidence(batches, rows)
    all_rows = [t for t in evidence["trades"] if t["strategy"] == strategy and
                int(t.get("expiry") or 0) == int(expiry) and int(t.get("signal_ts") or 0) >= int(since_ts)]
    invalid_links = [t for t in all_rows if t.get("link_status") != "linked" or not t.get("order_id") or
                     t.get("profit") is None or t.get("direction") not in ("call", "put") or not t.get("asset")]
    return all_rows, invalid_links, evidence["duplicate_orders"]


def forward_check_actual(base_trades, candidate_trades, criteria, invalid_links=0, duplicate_orders=0, resamples=1500, alpha=0.05):
    """Promotion gate using only exact settled broker net P/L from linked closed-batch trades."""
    base = summarize_actual(base_trades)
    candidate = summarize_actual(candidate_trades)
    days = len({time.strftime("%Y-%m-%d", time.gmtime(int(t.get("signal_ts") or t.get("ts") or 0)))
                for t in candidate_trades})
    if invalid_links or duplicate_orders:
        return {"verdict": "PENDING", "reason": f"broker evidence has {invalid_links} unlinked/incomplete forward trades and {duplicate_orders} duplicate orders; repair reconciliation first",
                "candidate": candidate, "baseline": base, "invalid_links": invalid_links, "duplicate_orders": duplicate_orders}
    if not base_trades or not all(t.get("profit") is not None for t in base_trades + candidate_trades):
        return {"verdict": "PENDING", "reason": "exact broker net P/L is incomplete; no promotion from partial results",
                "candidate": candidate, "baseline": base}
    if candidate["n"] < FORWARD_MIN_TRADES or days < FORWARD_MIN_DAYS:
        return {"verdict": "PENDING", "reason": f"{candidate['n']} broker-confirmed forward trades over {days} day(s); need {FORWARD_MIN_TRADES} over {FORWARD_MIN_DAYS}",
                "candidate": candidate, "baseline": base, "days": days}
    delta, p_value, lo, hi = stats.day_block_bootstrap_delta(_actual_daily(candidate_trades), _actual_daily(base_trades),
                                                             resamples, seed=29)
    candidate_ids = {str(t["order_id"]) for t in candidate_trades}
    blocked = [t for t in base_trades if str(t["order_id"]) not in candidate_ids]
    blocked_summary = summarize_actual(blocked)
    blocked_delta, blocked_p, blocked_lo, blocked_hi = stats.day_block_bootstrap_delta(
        {}, _actual_daily(blocked), resamples, seed=31)
    retention = candidate["n"] / max(1, base["n"])
    reasons = []
    if candidate["expectancy"] is None or candidate["expectancy"] <= 0:
        reasons.append("candidate's exact broker net expectancy is not positive")
    if candidate["max_drawdown"] > criteria.max_drawdown_units * 2:
        reasons.append(f"candidate forward drawdown {candidate['max_drawdown']} exceeds the safety research gate")
    if delta < experiments.MARGIN or lo <= 0 or p_value >= alpha:
        reasons.append(f"candidate's broker-net improvement is not statistically clear (delta {delta:+.3f}, CI [{lo:+.3f},{hi:+.3f}], p={p_value:.4f}, adjusted alpha={alpha:.5f})")
    if retention < MIN_TOTAL_RETENTION:
        reasons.append(f"candidate retains only {retention:.1%} of broker trades")
    if blocked_summary["n"] < MIN_REMOVED or blocked_summary["expectancy"] is None or blocked_summary["expectancy"] >= 0 or blocked_lo <= 0 or blocked_p >= alpha:
        reasons.append(f"blocked broker trades are not proven loss-making (n={blocked_summary['n']}, expectancy={blocked_summary['expectancy']}, p={blocked_p:.4f}, adjusted alpha={alpha:.5f})")
    info = {"delta_expectancy": round(delta, 4), "delta_ci95": [round(lo, 4), round(hi, 4)],
            "delta_p_value": round(p_value, 5), "candidate": candidate, "baseline": base,
            "blocked": blocked_summary, "blocked_ci_for_negative_net": [round(-blocked_hi, 4), round(-blocked_lo, 4)],
            "blocked_p_value": round(blocked_p, 5), "retention": round(retention, 4), "days": days, "adjusted_alpha": alpha}
    if not reasons:
        return {"verdict": "FORWARD_VALIDATED", "reasons": [], **info}
    if base["n"] >= 4 * FORWARD_MIN_TRADES and days >= 8:
        return {"verdict": "REJECTED", "reasons": reasons, **info}
    return {"verdict": "PENDING", "reason": "; ".join(reasons), **info}


# ---------------------------------------------------------------- ledger-derived overlay state
def overlay_state(ledger, strategy):
    """Promoted overlay + candidate statuses + what has been tested, all derived from the chain."""
    promoted, cands, tested = None, {}, {}
    for r in ledger.records("overlay_event"):
        p = r["payload"]
        if p.get("strategy") != strategy:
            continue
        if p["event"] == "tested":
            tested[p["hypothesis_id"]] = max(tested.get(p["hypothesis_id"], 0), p.get("span_days", 0))
            if p.get("verdict") == "BACKTEST_VALIDATED":
                cands[p["candidate_id"]] = {"status": "backtest_validated", "filters": p["filters"], "expiry": p["expiry"],
                                            "validated_at_ts": p["validated_at_ts"], "base_filters": p["base_filters"],
                                            "hypothesis_id": p["hypothesis_id"]}
        elif p["event"] in ("rejected", "promoted", "retired") and p["candidate_id"] in cands:
            cands[p["candidate_id"]]["status"] = {"rejected": "rejected", "promoted": "promoted", "retired": "retired"}[p["event"]]
            if p["event"] == "promoted":
                promoted = {"candidate_id": p["candidate_id"], "filters": cands[p["candidate_id"]]["filters"]}
            if p["event"] == "retired" and promoted and promoted["candidate_id"] == p["candidate_id"]:
                promoted = None
        elif p["event"] == "retired_all":
            promoted = None
    return {"promoted": promoted, "candidates": cands, "tested": tested}


def _hid(strategy, base_filters, param, value):
    return hashlib.sha256(json.dumps([strategy, base_filters, param, value], sort_keys=True).encode()).hexdigest()[:12]


def write_overlay(state_dir, strategy, state, ledger):
    path = os.path.join(state_dir, "overlay.json")
    if state["promoted"] is None:
        if os.path.exists(path):
            os.remove(path)
        return None
    version = "O-" + hashlib.sha256(json.dumps(state["promoted"]["filters"], sort_keys=True).encode()).hexdigest()[:10]
    doc = {"schema": 1, "strategy": strategy, "status": "promoted", "version": version, "filters": state["promoted"]["filters"],
           "ledger_head": ledger.head(), "note": "block-only learned filter; cannot change stake, limits, account or entries"}
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, indent=1, sort_keys=True)
    return doc


# ---------------------------------------------------------------- the review
def review_strategy(ledger, state_dir, batches, rows, strategy, batch_number, criteria, now, resamples=1500):
    result = {"strategy": strategy, "batch": batch_number, "verdict": "no_change", "hypotheses": [], "limitations": list(LIMITATIONS)}
    evidence = build_executed_evidence(batches, rows)
    trades = [t for t in evidence["trades"] if t["strategy"] == strategy]
    expiries = [t["expiry"] for t in trades if t.get("expiry")]
    expiry = max(set(expiries), key=expiries.count) if expiries else DEFAULT_EXPIRY.get(strategy, 2)
    result["expiry_minutes"] = expiry
    result["executed"] = summarize_actual(trades)
    result["broker_evidence"] = evidence["by_strategy"].get(strategy, {})
    result["duplicate_broker_orders"] = evidence["duplicate_orders"]
    result["candidate_test_basis"] = "shadow candle outcomes; broker-confirmed results are reported separately and remain authoritative for executed-trade performance"
    # Unlinked settled orders remain visible in broker-performance reporting, but cannot
    # steer learning hypotheses. Only trades reconciled to a unique journal signal count.
    linked_trades = [t for t in trades if t.get("link_status") == "linked"]
    result["loss_concentrations"] = loss_concentrations(linked_trades, criteria.payout)
    batch_trades = [t for t in trades if t.get("batch") == batch_number]
    profit = round(sum(float(t["profit"]) for t in batch_trades if t.get("profit") is not None), 2)
    result["batch_trades"] = {"n": len(batch_trades), "wins": sum(t["result"] == "win" for t in batch_trades),
                              "losses": sum(t["result"] == "loss" for t in batch_trades), "actual_profit": profit}
    ledger.append("lesson", {"strategy": strategy, "batch": batch_number, "executed": result["executed"], "this_batch": result["batch_trades"],
                             "loss_concentrations": result["loss_concentrations"][:5]})
    st = overlay_state(ledger, strategy)
    base_filters = st["promoted"]["filters"] if st["promoted"] else {}
    allobs = observations(rows, strategy, expiry)
    base_obs = apply_filters(allobs, base_filters)
    result["signals_available"] = len(allobs)
    if len(base_obs) < MIN_TRAIN_SIGNALS / experiments.TRAIN_FRACTION:
        result["verdict"] = "insufficient_data"
        result["note"] = (f"only {len(base_obs)} journal signals with outcomes for {strategy} at {expiry}m; "
                          f"need {int(MIN_TRAIN_SIGNALS / experiments.TRAIN_FRACTION)} before any change can be tested. Strategy unchanged.")
        return result
    stamps = [o["ts"] for o in base_obs]
    span = (min(stamps), max(stamps))
    cut, _ = experiments.split_points(span)
    train = [o for o in base_obs if o["ts"] < cut]
    span_days = (span[1] - span[0]) / 86400.0
    window = experiments.window_id(cut, span[1])
    prior = sum(1 for r in ledger.records("overlay_event") if r["payload"].get("event") == "tested" and r["payload"].get("window") == window)
    todo = []
    pending_hypotheses = {candidate.get("hypothesis_id") for candidate in st["candidates"].values()
                          if candidate.get("status") == "backtest_validated"}
    for h in generate_hypotheses(train, base_filters, criteria.payout, result["loss_concentrations"]):
        hid = _hid(strategy, base_filters, h["param"], h["value"])
        if hid in pending_hypotheses:
            h["verdict"], h["note"] = "WAITING_FOR_BROKER_FORWARD", "already passed historical validation; do not reuse forward data until the broker-confirmed forward gate resolves"
            result["hypotheses"].append({**h, "id": hid})
            continue
        if hid in st["tested"] and span_days < st["tested"][hid] * RETEST_GROWTH:
            h["verdict"], h["note"] = "SKIPPED", "already tested on essentially the same data"
            result["hypotheses"].append({**h, "id": hid})
            continue
        todo.append((hid, h))
    for hid, h in todo:
        cand_filters = merge_filters(base_filters, h["param"], h["value"])
        entry = {"id": hid, "param": h["param"], "value": h["value"], "rationale": h["rationale"]}
        if not validate_filters(cand_filters):
            entry.update(verdict="REFUSED", note="not an allowed block-only filter")
            result["hypotheses"].append(entry)
            continue
        res = backtest(base_obs, apply_filters(allobs, cand_filters), h["param"], criteria, prior, resamples)
        prior += 1
        entry.update(verdict=res["verdict"], failed_gates=res["failed_gates"], oos_delta_expectancy=res["oos_delta_expectancy"],
                     gates=res["gates"])
        ledger.append("overlay_event", {"event": "tested", "strategy": strategy, "hypothesis_id": hid, "candidate_id": hid,
                                        "filters": cand_filters, "base_filters": base_filters, "expiry": expiry, "window": window,
                                        "span_days": round(span_days, 2), "validated_at_ts": span[1], "verdict": res["verdict"],
                                        "failed_gates": res["failed_gates"], "oos_delta": res["oos_delta_expectancy"],
                                        "batch": batch_number, "rationale": h["rationale"]})
        result["hypotheses"].append(entry)
    if any(h.get("verdict") in ("BACKTEST_VALIDATED", "WAITING_FOR_BROKER_FORWARD") for h in result["hypotheses"]):
        result["verdict"] = "candidate_validated_awaiting_forward_test"
    elif not result["hypotheses"]:
        result["note"] = "no recurring loss concentration was statistically clear; the strategy is unchanged"
    else:
        result["note"] = "no proposed change passed the strict out-of-sample gates; the strategy is unchanged"
    return result


def forward_cycle(ledger, state_dir, rows, batches, criteria, now):
    """Forward-test candidates only on settled broker trades from closed batch archives."""
    events = []
    strategies = {r["payload"]["strategy"] for r in ledger.records("overlay_event")}
    for strategy in sorted(strategies):
        st = overlay_state(ledger, strategy)
        promoted_now = False
        prior_forward_tests = sum(1 for record in ledger.records("overlay_event")
                                  if record["payload"].get("strategy") == strategy and record["payload"].get("event") == "forward_tested")
        ordered = sorted(((cid, candidate) for cid, candidate in st["candidates"].items()
                          if candidate["status"] == "backtest_validated"),
                         key=lambda kv: kv[1]["validated_at_ts"])
        for cid, candidate in ordered:
            current = overlay_state(ledger, strategy)["promoted"]
            current_filters = current["filters"] if current else {}
            if candidate["base_filters"] != current_filters and not promoted_now:
                ledger.append("overlay_event", {"event": "rejected", "strategy": strategy, "candidate_id": cid,
                                                "why": "baseline changed since validation; re-test required"})
                events.append({"candidate": cid, "verdict": "REJECTED", "why": "baseline changed"})
                continue
            if promoted_now:
                continue
            forward_rows, invalid, duplicates = _forward_trade_rows(
                batches, rows, strategy, candidate["expiry"], candidate["validated_at_ts"])
            fingerprint = _trade_evidence_fingerprint(forward_rows, invalid, duplicates)
            last_fingerprint = next((record["payload"].get("evidence_fingerprint") for record in reversed(ledger.records("overlay_event"))
                                     if record["payload"].get("strategy") == strategy and
                                     record["payload"].get("candidate_id") == cid and
                                     record["payload"].get("event") == "forward_tested"), None)
            if fingerprint == last_fingerprint:
                events.append({"strategy": strategy, "candidate": cid, "verdict": "PENDING",
                               "reason": "no new broker-confirmed forward results since the last test"})
                continue
            usable = [t for t in forward_rows if t not in invalid]
            base_trades = [t for t in usable if not blocked_by(t, candidate["base_filters"])]
            candidate_trades = [t for t in usable if not blocked_by(t, candidate["filters"])]
            alpha = max(0.000001, 0.05 / (1 + prior_forward_tests))
            fw = forward_check_actual(base_trades, candidate_trades, criteria,
                                      invalid_links=len(invalid), duplicate_orders=len(duplicates), alpha=alpha)
            if "delta_expectancy" in fw:
                ledger.append("overlay_event", {"event": "forward_tested", "strategy": strategy, "candidate_id": cid,
                                                "adjusted_alpha": alpha, "verdict": fw["verdict"],
                                                "delta_expectancy": fw["delta_expectancy"],
                                                "delta_p_value": fw.get("delta_p_value"),
                                                "blocked_p_value": fw.get("blocked_p_value"), "evidence_fingerprint": fingerprint})
                prior_forward_tests += 1
            events.append({"strategy": strategy, "candidate": cid, **{
                k: fw[k] for k in ("verdict", "reason", "reasons", "delta_expectancy", "candidate", "baseline",
                                   "blocked", "delta_ci95", "delta_p_value", "invalid_links", "duplicate_orders") if k in fw}})
            if fw["verdict"] == "REJECTED":
                ledger.append("overlay_event", {"event": "rejected", "strategy": strategy, "candidate_id": cid, "forward": fw})
            elif fw["verdict"] == "FORWARD_VALIDATED" and validate_filters(candidate["filters"]):
                total = len(candidate_trades) / max(1, len(base_trades))
                if total >= MIN_TOTAL_RETENTION:
                    ledger.append("overlay_event", {"event": "promoted", "strategy": strategy, "candidate_id": cid, "forward": fw})
                    promoted_now = True
        write_overlay(state_dir, strategy, overlay_state(ledger, strategy), ledger)
    return events


ROLLBACK_MIN_TRADES = FORWARD_MIN_TRADES


def active_version(ledger, strategy):
    """'original' (the strategy's own rules) or the promoted learned-filter version, plus the full version history."""
    history = [{"version": "original", "since": None, "note": f"Strategy {strategy} exactly as coded"}]
    for r in ledger.records("overlay_event"):
        p = r["payload"]
        if p.get("strategy") != strategy or p["event"] not in ("promoted", "retired", "retired_all", "rolled_back"):
            continue
        history.append({"version": p["event"], "candidate": p.get("candidate_id"), "since": r["ts"], "note": p.get("why") or p.get("reason", "")})
    st = overlay_state(ledger, strategy)
    version = "original"
    if st["promoted"]:
        version = "O-" + hashlib.sha256(json.dumps(st["promoted"]["filters"], sort_keys=True).encode()).hexdigest()[:10]
    return version, history


def monitor_promoted(ledger, state_dir, rows, batches, criteria):
    """Monitor promoted filters using broker-confirmed settled trades; never roll back on shadow-only data."""
    events = []
    strategies = sorted({r["payload"]["strategy"] for r in ledger.records("overlay_event")})
    for strategy in strategies:
        state = overlay_state(ledger, strategy)
        if not state["promoted"]:
            continue
        cid = state["promoted"]["candidate_id"]
        candidate = state["candidates"].get(cid)
        since = max((r["ts"] for r in ledger.records("overlay_event")
                     if r["payload"].get("candidate_id") == cid and r["payload"]["event"] == "promoted"), default=None)
        if not candidate or since is None:
            continue
        forward_rows, invalid, duplicates = _forward_trade_rows(batches, rows, strategy, candidate["expiry"], since)
        fingerprint = _trade_evidence_fingerprint(forward_rows, invalid, duplicates)
        last_fingerprint = next((record["payload"].get("evidence_fingerprint") for record in reversed(ledger.records("overlay_event"))
                                 if record["payload"].get("strategy") == strategy and
                                 record["payload"].get("candidate_id") == cid and
                                 record["payload"].get("event") == "monitor_tested"), None)
        if fingerprint == last_fingerprint:
            events.append({"strategy": strategy, "candidate": cid, "verdict": "MONITORING",
                           "reason": "no new broker-confirmed settled trades since the last monitor check"})
            continue
        usable = [t for t in forward_rows if t not in invalid]
        without = [t for t in usable if not blocked_by(t, candidate["base_filters"])]
        with_filter = [t for t in usable if not blocked_by(t, candidate["filters"])]
        summary_with = summarize_actual(with_filter)
        summary_without = summarize_actual(without)
        days = len({time.strftime("%Y-%m-%d", time.gmtime(int(t.get("signal_ts") or 0))) for t in with_filter})
        event = {"strategy": strategy, "candidate": cid, "since_ts": since,
                 "with_filter": summary_with, "without_filter": summary_without,
                 "invalid_links": len(invalid), "duplicate_orders": len(duplicates)}
        if invalid or duplicates or summary_with["n"] < ROLLBACK_MIN_TRADES or days < FORWARD_MIN_DAYS or not summary_with["profit_values_complete"]:
            event.update(verdict="MONITORING", reason=f"need {ROLLBACK_MIN_TRADES} linked broker-confirmed trades over {FORWARD_MIN_DAYS} days with complete net P/L; currently {summary_with['n']} trades over {days} days, {len(invalid)} invalid links, {len(duplicates)} duplicate orders")
        else:
            delta, p_value, lo, hi = stats.day_block_bootstrap_delta(_actual_daily(with_filter), _actual_daily(without), 1500, seed=37)
            prior_monitor_tests = sum(1 for record in ledger.records("overlay_event")
                                      if record["payload"].get("strategy") == strategy and
                                      record["payload"].get("candidate_id") == cid and record["payload"].get("event") == "monitor_tested")
            alpha = max(0.000001, 0.05 / (1 + prior_monitor_tests))
            event.update(delta_expectancy=round(delta, 4), delta_ci95=[round(lo, 4), round(hi, 4)],
                         p_value=round(p_value, 5), adjusted_alpha=alpha)
            ledger.append("overlay_event", {"event": "monitor_tested", "strategy": strategy, "candidate_id": cid,
                                            "adjusted_alpha": alpha, "delta_expectancy": round(delta, 4),
                                            "delta_ci95": [round(lo, 4), round(hi, 4)], "p_value": round(p_value, 5),
                                            "evidence_fingerprint": fingerprint})
            if hi < 0 and p_value > 1 - alpha:
                reason = f"broker-confirmed net expectancy deteriorated ({delta:+.3f}, CI [{lo:+.3f},{hi:+.3f}])"
                ledger.append("overlay_event", {"event": "rolled_back", "strategy": strategy, "candidate_id": cid, "why": reason})
                ledger.append("overlay_event", {"event": "retired", "strategy": strategy, "candidate_id": cid, "why": "automatic rollback"})
                event.update(verdict="ROLLED_BACK", reason=reason)
            else:
                event.update(verdict="HEALTHY", reason="broker-confirmed results do not show statistically clear deterioration")
        events.append(event)
        write_overlay(state_dir, strategy, overlay_state(ledger, strategy), ledger)
    return events


def _next_action(version, reviews, monitored, forward):
    if any(m["verdict"] == "ROLLED_BACK" for m in monitored):
        return "A filter was rolled back; E runs on its original rules. New proposals need fresh data before they can be retested."
    if any(m["verdict"] == "MONITORING" for m in monitored):
        return "Keep collecting signals; the promoted filter is judged after enough forward signals."
    if any(f.get("verdict") == "PENDING" for f in forward) or any(r.get("verdict") == "candidate_validated_awaiting_forward_test" for r in reviews):
        return "Waiting for enough newer signals to forward-test the validated candidate."
    if any(r.get("verdict") == "insufficient_data" for r in reviews):
        return "Waiting for more journal signals with outcomes; the strategy stays unchanged."
    return "Study the next closed batch; the strategy stays on its current version."


def write_cycle_report(state_dir, ledger, reviewed, forward, monitored, now, eligibility_report=None, observability_report=None):
    """Plain-language report of one learning cycle (also kept permanently under reports/). Only real results are shown."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
    lines = [f"# Strategy learning cycle {stamp} UTC", ""]
    strategies = sorted({r["payload"].get("strategy") for r in ledger.records("lesson") if r["payload"].get("strategy")})
    if not strategies:
        lines.append("No strategy has enough completed trades to learn from yet. Nothing was changed.")
    if reviewed:
        lines.append("Batches reviewed this cycle: " + ", ".join(str(r["batch"]) for r in reviewed))
    else:
        lines.append("No new closed batch this cycle (forward tests and monitoring still ran).")
    lines.append("")
    for strategy in strategies:
        version, history = active_version(ledger, strategy)
        lessons = [r["payload"] for r in ledger.records("lesson") if r["payload"].get("strategy") == strategy]
        mine = [(r, rv) for r in reviewed for rv in r["reviews"] if rv.get("strategy") == strategy]
        lines += [f"## Strategy {strategy} — current version: {version}", ""]
        for r, rv in mine:
            bt = rv.get("batch_trades") or {}
            lines.append(f"- **Batch {r['batch']}** ({r.get('stop_reason')}): {bt.get('n', 0)} {strategy} trades analysed, "
                         f"{bt.get('wins', 0)} wins / {bt.get('losses', 0)} losses, actual P/L ${bt.get('actual_profit', 0):+.2f}. Verdict: {rv['verdict']}.")
            if rv.get("note"):
                lines.append(f"  - {rv['note']}")
        if lessons:
            ex = lessons[-1]["executed"]
            lines.append(f"- All {strategy} trades studied so far: {ex.get('n', 0)} settled, win rate {ex.get('win_rate')}, expectancy {ex.get('expectancy')}.")
            for c in lessons[-1]["loss_concentrations"][:3]:
                clear = "statistically clear" if c.get("statistically_clear") else "not yet statistically clear"
                lines.append(f"- Weakness seen: {c['dimension']} {c['value']} lost {c['losses']} of {c['n']} ({clear}).")
        for r, rv in mine:
            for h in rv.get("hypotheses", []):
                lines.append(f"- Proposed: block {h.get('param')} = {h.get('value')} ({h.get('rationale', '')}). Historical (out-of-sample) test: {h.get('verdict')}"
                             + (f", failed gates: {', '.join(h['failed_gates'])}" if h.get("failed_gates") else "")
                             + (f", out-of-sample gain {h['oos_delta_expectancy']}" if h.get("oos_delta_expectancy") is not None else "") + ".")
        for ev in forward:
            if ev.get("strategy") == strategy:
                detail = ev.get("reason") or "; ".join(ev.get("reasons") or []) or f"gain {ev.get('delta_expectancy')}"
                lines.append(f"- Forward test of candidate {ev.get('candidate')}: {ev.get('verdict')} — {detail}")
        for ev in monitored:
            if ev["strategy"] == strategy:
                lines.append(f"- Monitoring promoted filter {ev['candidate']}: {ev['verdict']} — {ev['reason']}")
        applied = [h for h in history if h["version"] == "promoted"]
        rolled = [h for h in history if h["version"] == "rolled_back"]
        lines.append(f"- Applied so far: {len(applied)}; rolled back so far: {len(rolled)}.")
        if len(history) > 1:
            lines.append("- Version history: " + " → ".join(h["version"] for h in history))
        lines.append(f"- **Next learning action:** {_next_action(version, [rv for _, rv in mine], [m for m in monitored if m['strategy'] == strategy], [f for f in forward if f.get('strategy') == strategy])}")
        lines.append("")
    if observability_report:
        actual = observability_report["broker_confirmed"]
        quality = observability_report["data_quality"]
        freshness = observability_report["status_freshness"]
        lines += ["## Broker-confirmed performance and data quality", "",
                  f"- Closed-archive trades: {actual['n']} ({actual['wins']} wins / {actual['losses']} losses / {actual['draws']} draws); net ${actual['net']}; expectancy ${actual['expectancy']} per trade; realised net per stake {actual['realised_net_per_stake']}; PF {actual['profit_factor']}; max drawdown ${actual['max_drawdown']}.",
                  f"- Journal link coverage: {quality['journal_link_coverage']:.1%}; missing journal IDs {quality['missing_journal_id']}; missing journal rows {quality['journal_row_missing']}; missing broker order IDs {quality.get('missing_broker_order_id', 0)}; missing journal order IDs {quality.get('missing_journal_order_id', 0)}; order-ID mismatches {quality['order_id_mismatch']}.",
                  f"- Journal-result mismatches: {quality['journal_result_mismatches']}; shadow-result mismatches: {quality['shadow_result_mismatches']}; missing realised net values: {quality['missing_realised_net']}; missing/invalid stakes: {quality.get('missing_or_invalid_stake', 0)}; duplicate order IDs: {quality['duplicate_order_ids']}.",
                  f"- Scanner status snapshot: {freshness['freshness']} (updated {freshness.get('updated_utc')}, age {freshness.get('age_minutes')} minutes). {freshness.get('reason', '')}",
                  "- A stale status snapshot is last-known information only, not proof of current AUTO, account, open-order or scanner state.", ""]
        history = observability_report.get("scan_decision_history") or {}
        lines.append(f"- Persisted scan decisions (latest up to {history.get('analysis_limit', 50000)} unique): {history.get('total', 0)}; by status {history.get('by_status', {})}; by strategy {history.get('by_strategy', {})}.")
        for reason, count in list((history.get("top_rejection_reasons") or {}).items())[:10]:
            lines.append(f"  - Persisted rejection reason: {reason}: {count}")
        for decision in list(history.get("recent") or [])[-20:]:
            lines.append(f"  - Persisted decision: {decision.get('status')} — {decision.get('asset')} {str(decision.get('direction') or '').upper()} ({decision.get('strategy')}); reason: {decision.get('reason') or 'none'}.")
        last = observability_report.get("last_known_status") or {}
        if last:
            lines.append(f"- Last-known scanner: account {last.get('account')}; broker PRACTICE verified {last.get('practice_verified_by_broker')}; AUTO {last.get('auto_mode')}; strategy {last.get('strategy')}; order execution {last.get('order_execution')}.")
            batch = last.get("batch") or {}
            orders = last.get("orders") or {}
            lines.append(f"- Last-known batch {batch.get('batch')}: {batch.get('status')}; net {batch.get('net')}; accepted {batch.get('accepted')}; open {batch.get('open')}; learning {((batch.get('learning') or {}).get('status'))}.")
            lines.append(f"- Last-known order counts: accepted {orders.get('accepted')}; rejected {orders.get('rejected')}; unknown {orders.get('unknown')}; open {orders.get('open')}.")
            scan = last.get("last_scan") or {}
            for reason, count in list((scan.get("top_rejections") or {}).items())[:8]:
                lines.append(f"  - Last-known scan rejection: {reason}: {count}")
            for decision in list(scan.get("decisions") or [])[:30]:
                lines.append(f"  - Last-scan decision: {decision.get('status')} — {decision.get('asset')} {str(decision.get('direction') or '').upper()} ({decision.get('strategy')}); reason: {decision.get('reason') or 'none'}; regime: {decision.get('regime') or 'unknown'}.")
        for dimension in ("strategy", "asset", "market_type", "direction", "hour_utc", "regime", "expiry_minutes"):
            groups = observability_report["breakdowns"].get(dimension) or {}
            if groups:
                lines.append(f"- Actual broker breakdown by {dimension}:")
                for key, summary in sorted(groups.items(), key=lambda item: (-item[1]["n"], item[0]))[:12]:
                    lines.append(f"  - {key}: n={summary['n']}, net=${summary['net']}, expectancy=${summary['expectancy']}, PF={summary['profit_factor']}, DD=${summary['max_drawdown']}.")
        lines.append("")
    if eligibility_report:
        active = eligibility_report.get("active_strategy") or "unknown"
        lines += ["## Strategy eligibility (broker-confirmed results only)", "",
                  f"- Current selected strategy: {active}. This report does not change it.",
                  "- No-trade baseline expectancy: $0.00 per trade. Eligibility is advisory; switching still requires explicit owner approval.", ""]
        for strategy, item in eligibility_report["strategies"].items():
            summary = item["summary"]
            lines.append(f"- **{strategy}: {item['status']}** — {summary['n']} settled trades; net {summary['net']}; expectancy {summary['expectancy']}; PF {summary['profit_factor']}; max drawdown {summary['max_drawdown']}; active trade days {item['stability']['active_trade_days']}; journal-link coverage {item['data_quality']['link_coverage']:.1%}.")
            baseline = item.get("no_trade_baseline") or {}
            lines.append(f"  - Versus no-trade ($0 expectancy): delta {baseline.get('delta_expectancy')}, 95% CI {baseline.get('ci95')}, p={baseline.get('p_value')}.")
            comparison = item.get("incumbent_comparison") or {}
            if comparison.get("status") == "comparable":
                lines.append(f"  - Versus incumbent {active} on {comparison['common_days']} common days: delta {comparison['delta_expectancy']}, 95% CI {comparison['ci95']}, p={comparison['p_value']}.")
            elif comparison.get("status") == "insufficient_common_days":
                lines.append(f"  - Versus incumbent {active}: only {comparison['common_days']} common days; comparison is not conclusive.")
            for reason in item["reasons"]:
                lines.append(f"  - {reason}")
        lines.append("")
    lines += ["Learning can only BLOCK signals. It cannot change the $1 stake, $20 loss limit, $30 profit target, 100-trade cap, PRACTICE-only rule, expiry or entry conditions.",
              f"Ledger head: {ledger.head()}"]
    os.makedirs(os.path.join(state_dir, "reports"), exist_ok=True)
    text = "\n".join(lines) + "\n"
    for path in (os.path.join(state_dir, "strategy_report.md"), os.path.join(state_dir, "reports", f"strategy-cycle-{stamp}.md")):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    return text


def retire_overlay(state_dir, strategy, reason, clock=time.time):
    ledger = Ledger(os.path.join(state_dir, "ledger.jsonl"), clock=clock)
    ledger.append("overlay_event", {"event": "retired_all", "strategy": strategy, "reason": reason})
    write_overlay(state_dir, strategy, overlay_state(ledger, strategy), ledger)


def review_pending_batches(state_dir, batches_dir, journal_patterns, repo_dir=".", clock=time.time, resamples=1500, active_strategy_file="", status_file=""):
    """Entry point used by `python -m learning review-batches`. Never raises for ordinary data problems."""
    now = float(clock())
    os.makedirs(state_dir, exist_ok=True)
    reviews = os.path.join(state_dir, "batch_reviews")
    os.makedirs(reviews, exist_ok=True)
    ledger = Ledger(os.path.join(state_dir, "ledger.jsonl"), clock=clock)
    ok, problem = ledger.verify()
    if not ok:
        return {"aborted": f"ledger integrity check failed: {problem}"}
    problems = verify_scanner_invariants(repo_dir) if repo_dir else []
    if problems:
        ledger.append("safety_block", {"problems": problems})
        return {"aborted": "execution safety invariants changed: " + "; ".join(problems)}
    criteria = Criteria()
    batches = load_batches(batches_dir)
    rows = load_journal_rows(journal_patterns)
    done = []
    for batch in batches:
        number = int(batch.get("batch", 0))
        path = os.path.join(reviews, f"batch-{number:04d}.json")
        if batch.get("status") != "closed" or not batch.get("stop_reason") or os.path.exists(path):   # unfinished, or already reviewed
            continue
        per_strategy = defaultdict(int)
        for t in batch.get("trades", []):
            if t.get("state") in (SETTLED_WIN, SETTLED_LOSS, SETTLED_DRAW):
                per_strategy[str(t.get("strategy", "")).upper()] += 1
        record = {"batch": number, "stop_reason": batch.get("stop_reason"), "net": batch.get("net"), "reviews": [], "safety": [], "created_ts": now}
        for strategy, n in sorted(per_strategy.items()):
            if strategy in SIGNAL_ONLY or not strategy:
                record["safety"].append(f"{strategy or '?'} appears in the batch trades but is signal-only: refused; this is a bug to investigate")
                ledger.append("safety_block", {"problems": [record["safety"][-1]], "batch": number})
                continue
            if n < MIN_STRATEGY_TRADES:
                record["reviews"].append({"strategy": strategy, "verdict": "skipped", "note": f"only {n} settled trades in this batch"})
                continue
            record["reviews"].append(review_strategy(ledger, state_dir, batches[:], rows, strategy, number, criteria, now, resamples))
        verdicts = [r["verdict"] for r in record["reviews"]] or ["no_trades"]
        record["verdict"] = ("refused" if record["safety"] else
                             "candidate_validated_awaiting_forward_test" if "candidate_validated_awaiting_forward_test" in verdicts else
                             "insufficient_data" if "insufficient_data" in verdicts else "no_change")
        record["invariants"] = INVARIANTS
        ledger.append("batch_review", {"batch": number, "verdict": record["verdict"],
                                       "strategies": [r["strategy"] for r in record["reviews"]]})
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=1, sort_keys=True, default=str)
        done.append(record)
    monitored = monitor_promoted(ledger, state_dir, rows, batches, criteria)       # broker-confirmed only
    forward = forward_cycle(ledger, state_dir, rows, batches, criteria, now)
    active_strategy = eligibility.load_active_strategy(active_strategy_file) if active_strategy_file else ""
    eligibility_report = eligibility.build_eligibility_report(batches, rows, active_strategy, criteria)
    status_snapshot = observability.load_status(status_file)
    scan_decisions = load_journal_decisions(journal_patterns)
    observability_report = observability.build_observability_report(
        batches, rows, status_snapshot, now=datetime.fromtimestamp(now, timezone.utc),
        scan_decisions=scan_decisions)
    with open(os.path.join(state_dir, "strategy_eligibility.json"), "w", encoding="utf-8") as handle:
        json.dump(eligibility_report, handle, indent=1, sort_keys=True, default=str)
    with open(os.path.join(state_dir, "observability.json"), "w", encoding="utf-8") as handle:
        json.dump(observability_report, handle, indent=1, sort_keys=True, default=str)
    write_cycle_report(state_dir, ledger, done, forward, monitored, now, eligibility_report, observability_report)
    return {"reviewed": [{"batch": r["batch"], "verdict": r["verdict"]} for r in done], "forward": forward,
            "monitored": monitored, "strategy_eligibility": eligibility_report,
            "observability": observability_report, "ledger_head": ledger.head()}
