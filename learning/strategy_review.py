"""Loss review for the strategy that is ACTUALLY trading (B, M, E or F), triggered by a closed batch.

Pipeline (every step is recorded in the hash-chained ledger):
  1. read the closed batch (batches/batch-NNNN.json written by the scanner) and decide WHICH strategy traded;
     a signal-only strategy (none today) is refused outright;
  2. analyse the executed trades and the strategy's whole signal journal for recurring loss concentrations
     (hour, asset, market regime, direction);
  3. generate one-element hypotheses ("block hour 14", "block asset X", ...) from the TRAINING part of the journal only;
  4. backtest each on the later, unseen part of the journal (chronological split, 3 folds, day-block bootstrap, trade retention,
     drawdown) against the same strategy's unfiltered signals;
  5. a candidate that passes is only `backtest_validated`; it is PROMOTED only after a forward test on signals that arrived
     after validation (PRACTICE scanner signals with their measured outcomes), with enough trades and days;
  6. the promoted overlay is BLOCK-ONLY: it can skip signals (hour/asset/regime/direction) and nothing else. It cannot touch the
     stake, the batch limits, the account, the expiry or the strategy's entry rules.
If anything fails or evidence is thin, the existing strategy is kept unchanged.

Limitations are written into every review: journal signals are capped per hour and are not exposure-limited, outcomes are the
broker-timestamp rule applied to closed candles, and OTC prices are synthetic.
"""
import glob
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from collections import defaultdict

import strategy_overlay
from learning import experiments, stats
from learning.criteria import Criteria
from learning.ledger import Ledger
from learning.safety import INVARIANTS, verify_scanner_invariants
from trade_stats import breakeven_win_rate, summarize

SIGNAL_ONLY = ()               # no strategy is signal-only any more; kept so a future one can be refused again
DEFAULT_EXPIRY = {"B": 2, "M": 1, "E": 15, "F": 2}
# Strategy E was the EMA Precision Pullback (2-minute orders) until 2026-12-26 13:45:41 UTC, then the Bollinger+RSI
# reversion (~15-minute orders). They are different strategies that happen to share the name "E": the learning loop must
# never mix their trades or signals. Only data from the current rule era is studied.
E_ERA_START_TS = 1798292741
E_ERA_MIN_EXPIRY_MINUTES = 10          # EMA-era orders were 2 minutes; Bollinger orders are 10-20
REVIEW_EXPIRY = {"E": 15}              # the declared order target; shadow outcomes are measured at exactly this expiry
MIN_STRATEGY_TRADES = 5        # settled trades of a strategy in a batch before it is reviewed at all
MIN_GROUP = 15                 # observations in a group before it can become a hypothesis
MIN_TRAIN_SIGNALS = 150
MAX_HYPOTHESES = 4
# OWNER DECISION (2026-12-29): the learning system REPORTS ONLY. It may never switch a learned filter on by itself. A candidate
# that passes backtest and forward test is recorded as a RECOMMENDATION for the owner; it is not promoted, no overlay.json is
# written, and the scanner keeps the strategy's own rules. Only the owner can change this constant (a code change they approve).
AUTO_PROMOTE = False
MIN_TOTAL_RETENTION = 0.4      # an overlay may never remove more than 60% of the strategy's signals
MIN_REMOVED = 20               # blocked signals needed (out of sample) to judge that the blocked group really loses
FORWARD_MIN_TRADES = 50
FORWARD_MIN_DAYS = 2
RETEST_GROWTH = 1.3
REVIEW_SCHEMA_VERSION = 3  # executed-trade loss hints now seed training-only hypotheses; re-run older batch reviews
SETTLED_WIN, SETTLED_LOSS, SETTLED_DRAW = "won", "lost", "draw"
LIMITATIONS = ("Journal signals are capped per hour and are not limited by the 3-open/1-per-asset exposure rule.",
               "Outcomes use the broker expiry-timestamp rule on closed candles; OTC prices are broker-synthetic.",
               "Forward evidence is later PRACTICE scanner signals with measured outcomes, not extra orders.")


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
                    for row in json.load(handle).get("rows", []):
                        if row.get("id"):
                            rows[row["id"]] = row
            except (OSError, ValueError, AttributeError):
                continue
    return sorted(rows.values(), key=lambda r: r.get("ts", 0))


def observations(rows, strategy, expiry):
    """Signals of ONE strategy with their measured outcome at its traded expiry."""
    out = []
    for r in rows:
        if str(r.get("strategy", "")).upper() != strategy:
            continue
        shadow = r.get("shadow") or {}
        res = shadow.get(str(expiry), shadow.get(expiry))
        # Current SignalJournal schema stores {target_ts, result}; older journals stored
        # the outcome string directly. Accept both so the reviewer learns from real data.
        if isinstance(res, dict):
            res = res.get("result")
        if res not in ("win", "loss", "draw") or r.get("direction") not in ("call", "put"):
            continue
        ts = int(r.get("ts", 0))
        if strategy == "E" and ts < E_ERA_START_TS:
            continue                      # retired EMA-era signal
        out.append({"id": r["id"], "ts": ts, "day": time.strftime("%Y-%m-%d", time.gmtime(ts)), "hour": time.gmtime(ts).tm_hour,
                    "asset": r.get("asset", ""), "direction": r["direction"], "regime": r.get("regime", ""),
                    "result": res, "conditions": r.get("conditions") or {}})
    return sorted(out, key=lambda o: (o["ts"], o["id"]))


def _trade_timestamp(trade):
    """UTC epoch for an executed trade; missing timestamps are excluded from training hints."""
    raw = trade.get("reserved_at") or trade.get("settled_at")
    if isinstance(raw, (int, float)):
        return int(raw)
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())
    except (TypeError, ValueError, OverflowError):
        return None


def executed_trades(batches, strategy):
    out = []
    for b in batches:
        for t in b.get("trades", []):
            if str(t.get("strategy", "")).upper() == strategy and t.get("state") in (SETTLED_WIN, SETTLED_LOSS, SETTLED_DRAW):
                if strategy == "E" and int(t.get("expiry") or 0) < E_ERA_MIN_EXPIRY_MINUTES:
                    continue              # retired EMA-era order (2-minute expiry)
                out.append({"batch": b.get("batch"), "asset": t.get("asset", ""), "direction": t.get("direction", ""),
                            "regime": t.get("regime", ""), "hour": t.get("hour"), "expiry": t.get("expiry"),
                            "ts": _trade_timestamp(t),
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
    """Where the executed trades lost, ranked by dollars lost. Flags only what is statistically clear."""
    be = breakeven_win_rate(payout)
    out = []
    for dim in ("hour", "asset", "regime", "direction"):
        groups = defaultdict(list)
        for t in trades:
            if t.get(dim) not in (None, ""):
                groups[t[dim]].append(t["result"])
        for value, results in groups.items():
            s = summarize(results, payout)
            if s["n"] >= 3 and s["wins"] / max(1, s["wins"] + s["losses"]) < be:
                out.append({"dimension": dim, "value": value, "n": s["n"], "wins": s["wins"], "losses": s["losses"],
                            "net_stakes": round(s["wins"] * payout - s["losses"], 2),
                            "statistically_clear": s["n"] >= MIN_GROUP and s["wilson_high"] < be})
    return sorted(out, key=lambda r: r["net_stakes"])[:8]


def generate_hypotheses(train, base_filters, payout, hint_trades=None):
    """Create one-variable candidates from training signals and executed TRAINING-trade loss hints.

    Executed-trade hints can suggest what to test, but never promote a rule: every candidate must
    still pass the untouched chronological OOS test and later forward test.
    """
    be = breakeven_win_rate(payout)
    hinted = {(h["dimension"], str(h["value"])) for h in (hint_trades or []) if h.get("statistically_clear")}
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

    # Use statistically clear losses from executed trades in the TRAINING time window to seed
    # hypotheses that sparse/capped journal sampling might otherwise fail to propose.
    # The held-out journal period remains untouched and decides whether each candidate survives.
    existing = {(c["param"], str(c["value"])) for c in cands}
    for hint in hint_trades or []:
        if not hint.get("statistically_clear"):
            continue
        dim, value = hint.get("dimension"), hint.get("value")
        param = {"hour": "blocked_hours_utc", "asset": "blocked_assets", "regime": "blocked_regimes"}.get(dim)
        candidate_value = value
        if dim == "direction":
            if base_filters.get("direction", "both") != "both" or value not in ("call", "put"):
                continue
            param, candidate_value = "direction", ("put" if value == "call" else "call")
        if not param or (param != "direction" and candidate_value in base_filters.get(param, [])):
            continue
        key = (param, str(candidate_value))
        if key in existing:
            continue
        n = int(hint.get("n", 0))
        net = float(hint.get("net_stakes", 0.0))
        cands.append({"param": param, "value": candidate_value, "n_train": n,
                      "train_expectancy": net / n if n else None, "hinted_by_batch": True,
                      "source": "executed_training_trades", "blocked_value": value})
        existing.add(key)

    if base_filters.get("direction", "both") == "both":
        by_dir = {d: summarize(r, payout) for d, r in _group(train, "direction").items()}
        for bad, good in (("call", "put"), ("put", "call")):
            if bad in by_dir and good in by_dir and by_dir[bad]["n"] >= MIN_GROUP * 2 and by_dir[bad]["wilson_high"] < be:
                key = ("direction", str(good))
                if key not in existing:
                    cands.append({"param": "direction", "value": good, "n_train": by_dir[bad]["n"],
                                  "train_expectancy": by_dir[bad]["expectancy"], "hinted_by_batch": False})
                    existing.add(key)
    cands.sort(key=lambda c: (not c["hinted_by_batch"], c["train_expectancy"] if c["train_expectancy"] is not None else 0))
    out = []
    for c in cands[:MAX_HYPOTHESES]:
        if c.get("source") == "executed_training_trades":
            if c["param"] == "direction":
                c["rationale"] = (f"executed training trades showed {c['blocked_value']} losing clearly "
                                  f"(n={c['n_train']}); test allowing only {c['value'].upper()}")
            else:
                c["rationale"] = (f"executed training trades with {c['param']}={c['value']} lost clearly "
                                  f"(n={c['n_train']}, expectancy {c['train_expectancy']:+.3f} per $1)")
        else:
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


def forward_check(base_obs, cand_obs, since_ts, criteria):
    fb = [o for o in base_obs if o["ts"] >= since_ts]
    fc = [o for o in cand_obs if o["ts"] >= since_ts]
    sb, sc = (summarize([o["result"] for o in x], criteria.payout) for x in (fb, fc))
    days = len({o["day"] for o in fc})
    if sc["n"] < FORWARD_MIN_TRADES or days < FORWARD_MIN_DAYS:
        return {"verdict": "PENDING", "reason": f"{sc['n']} forward trades over {days} day(s); need {FORWARD_MIN_TRADES} over {FORWARD_MIN_DAYS}",
                "candidate": sc, "baseline": sb}
    delta = (sc["expectancy"] or 0) - (sb["expectancy"] or 0)
    reasons = []
    if delta < experiments.MARGIN:
        reasons.append(f"forward gain {delta:+.3f} is below the {experiments.MARGIN} margin")
    if sc["wilson_high"] < sc["breakeven"]:
        reasons.append("forward win-rate upper bound is below break-even")
    rem = removed_group_test(fb, fc, criteria.payout)
    if rem["n"] < MIN_REMOVED or rem["p_loses"] >= 0.05:
        reasons.append(f"the blocked forward signals did not lose significantly (n={rem['n']}, p={rem['p_loses']})")
    info = {"delta_expectancy": round(delta, 4), "candidate": sc, "baseline": sb, "blocked": rem}
    if reasons and sc["n"] >= 4 * FORWARD_MIN_TRADES:
        return {"verdict": "REJECTED", "reasons": reasons, **info}
    if reasons:
        return {"verdict": "PENDING", "reason": "; ".join(reasons), **info}
    return {"verdict": "FORWARD_VALIDATED", "reasons": [], **info}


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
    return hashlib.sha256(json.dumps([REVIEW_SCHEMA_VERSION, strategy, base_filters, param, value], sort_keys=True).encode()).hexdigest()[:12]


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
    trades = executed_trades(batches, strategy)
    expiries = [t["expiry"] for t in trades if t.get("expiry")]
    expiry = REVIEW_EXPIRY.get(strategy) or (max(set(expiries), key=expiries.count) if expiries else DEFAULT_EXPIRY.get(strategy, 2))
    result["expiry_minutes"] = expiry
    result["executed"] = summarize([t["result"] for t in trades], criteria.payout)
    result["loss_concentrations"] = loss_concentrations(trades, criteria.payout)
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
    # Executed-trade hints are restricted to the same chronological training window as the
    # journal analysis. Never let held-out outcomes influence which hypotheses are proposed.
    train_trades = [t for t in trades if t.get("ts") is not None and t["ts"] < cut]
    train_loss_hints = loss_concentrations(train_trades, criteria.payout)
    for h in generate_hypotheses(train, base_filters, criteria.payout, train_loss_hints):
        hid = _hid(strategy, base_filters, h["param"], h["value"])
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
    if any(h.get("verdict") == "BACKTEST_VALIDATED" for h in result["hypotheses"]):
        result["verdict"] = "candidate_validated_awaiting_forward_test"
    elif not result["hypotheses"]:
        result["note"] = "no recurring loss concentration was statistically clear; the strategy is unchanged"
    else:
        result["note"] = "no proposed change passed the strict out-of-sample gates; the strategy is unchanged"
    return result


def forward_cycle(ledger, state_dir, rows, criteria, now):
    """Forward-test every backtest-validated candidate; promote at most one."""
    events = []
    strategies = {r["payload"]["strategy"] for r in ledger.records("overlay_event")}
    for strategy in sorted(strategies):
        st = overlay_state(ledger, strategy)
        promoted_now = False
        ordered = sorted(((cid, c) for cid, c in st["candidates"].items() if c["status"] == "backtest_validated"),
                         key=lambda kv: kv[1]["validated_at_ts"])
        for cid, c in ordered:
            allobs = observations(rows, strategy, c["expiry"])
            current = overlay_state(ledger, strategy)["promoted"]
            current_filters = current["filters"] if current else {}
            if c["base_filters"] != current_filters and not promoted_now:
                # the incumbent changed since this candidate was validated: it must be re-derived, not promoted blindly
                ledger.append("overlay_event", {"event": "rejected", "strategy": strategy, "candidate_id": cid,
                                                "why": "baseline changed since validation; re-test required"})
                events.append({"candidate": cid, "verdict": "REJECTED", "why": "baseline changed"})
                continue
            if promoted_now:
                continue
            fw = forward_check(apply_filters(allobs, c["base_filters"]), apply_filters(allobs, c["filters"]), c["validated_at_ts"], criteria)
            events.append({"strategy": strategy, "candidate": cid, **{k: fw[k] for k in fw if k in ("verdict", "reason", "reasons", "delta_expectancy")}})
            if fw["verdict"] == "REJECTED":
                ledger.append("overlay_event", {"event": "rejected", "strategy": strategy, "candidate_id": cid, "forward": fw})
            elif fw["verdict"] == "FORWARD_VALIDATED" and validate_filters(c["filters"]):
                total = len(apply_filters(allobs, c["filters"])) / max(1, len(allobs))
                if total >= MIN_TOTAL_RETENTION and not AUTO_PROMOTE:
                    already = any(r["payload"].get("event") == "recommended" and r["payload"].get("candidate_id") == cid
                                  for r in ledger.records("overlay_event"))
                    if not already:
                        ledger.append("overlay_event", {"event": "recommended", "strategy": strategy, "candidate_id": cid,
                                                        "filters": c["filters"], "forward": fw,
                                                        "note": "recommended to the owner; NOT applied (report-only mode)"})
                    events[-1]["verdict"] = "RECOMMENDED_NOT_APPLIED"
                elif total >= MIN_TOTAL_RETENTION:
                    ledger.append("overlay_event", {"event": "promoted", "strategy": strategy, "candidate_id": cid, "forward": fw})
                    promoted_now = True
        st = overlay_state(ledger, strategy)
        write_overlay(state_dir, strategy, st, ledger)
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


def monitor_promoted(ledger, state_dir, rows, criteria):
    """Forward-monitor every PROMOTED filter against what the strategy would have done without it; roll back if it is worse."""
    events = []
    for strategy in sorted({r["payload"]["strategy"] for r in ledger.records("overlay_event")}):
        st = overlay_state(ledger, strategy)
        if not st["promoted"]:
            continue
        cid = st["promoted"]["candidate_id"]
        cand = st["candidates"].get(cid)
        since = max((r["ts"] for r in ledger.records("overlay_event")
                     if r["payload"].get("candidate_id") == cid and r["payload"]["event"] == "promoted"), default=None)
        if not cand or since is None:
            continue
        allobs = observations(rows, strategy, cand["expiry"])
        without = [o for o in apply_filters(allobs, cand["base_filters"]) if o["ts"] >= since]
        with_filter = [o for o in apply_filters(allobs, cand["filters"]) if o["ts"] >= since]
        sb, sc = (summarize([o["result"] for o in x], criteria.payout) for x in (without, with_filter))
        ev = {"strategy": strategy, "candidate": cid, "since_ts": since, "with_filter": sc, "without_filter": sb}
        if sc["n"] < ROLLBACK_MIN_TRADES:
            ev.update(verdict="MONITORING", reason=f"{sc['n']} of {ROLLBACK_MIN_TRADES} post-promotion signals so far")
        else:
            delta = (sc["expectancy"] or 0) - (sb["expectancy"] or 0)
            reasons = []
            if delta < 0:
                reasons.append(f"with the filter the strategy did worse than without it ({delta:+.3f} per trade)")
            if sc["wilson_high"] < sc["breakeven"]:
                reasons.append("win-rate upper bound fell below break-even")
            ev["delta_expectancy"] = round(delta, 4)
            if reasons:
                ledger.append("overlay_event", {"event": "rolled_back", "strategy": strategy, "candidate_id": cid, "why": "; ".join(reasons)})
                ledger.append("overlay_event", {"event": "retired", "strategy": strategy, "candidate_id": cid, "why": "automatic rollback"})
                ev.update(verdict="ROLLED_BACK", reason="; ".join(reasons))
            else:
                ev.update(verdict="HEALTHY", reason="forward results are no worse than the original rules")
        events.append(ev)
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


def write_cycle_report(state_dir, ledger, reviewed, forward, monitored, now):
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


def review_pending_batches(state_dir, batches_dir, journal_patterns, repo_dir=".", clock=time.time, resamples=1500):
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
        if batch.get("status") != "closed" or not batch.get("stop_reason"):
            continue
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as handle:
                    previous_review = json.load(handle)
                if int(previous_review.get("review_schema_version", 0)) >= REVIEW_SCHEMA_VERSION:
                    continue
            except (OSError, ValueError, TypeError):
                pass  # malformed/stale review: rebuild it from the archived batch and journal
        per_strategy = defaultdict(int)
        for t in batch.get("trades", []):
            if t.get("state") in (SETTLED_WIN, SETTLED_LOSS, SETTLED_DRAW):
                per_strategy[str(t.get("strategy", "")).upper()] += 1
        record = {"batch": number, "review_schema_version": REVIEW_SCHEMA_VERSION, "stop_reason": batch.get("stop_reason"), "net": batch.get("net"), "reviews": [], "safety": [], "created_ts": now}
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
        ledger.append("batch_review", {"batch": number, "review_schema_version": REVIEW_SCHEMA_VERSION, "verdict": record["verdict"],
                                       "strategies": [r["strategy"] for r in record["reviews"]]})
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=1, sort_keys=True, default=str)
        done.append(record)
    monitored = monitor_promoted(ledger, state_dir, rows, criteria)       # a promoted filter is watched BEFORE new promotions
    forward = forward_cycle(ledger, state_dir, rows, criteria, now)
    write_cycle_report(state_dir, ledger, done, forward, monitored, now)
    return {"reviewed": [{"batch": r["batch"], "verdict": r["verdict"]} for r in done], "forward": forward,
            "monitored": monitored, "ledger_head": ledger.head()}
