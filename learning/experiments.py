"""Controlled experiments: one variable, same data, same rules, strict out-of-sample gates.

Design (fixed before any result is seen and written to the ledger first = pre-registration):
  * candidate differs from the incumbent baseline in exactly one parameter (enforced; otherwise the experiment is refused)
  * both replay the identical candles under the identical execution rules (entry delay, broker expiry rule, <=3 open, 1/asset)
  * the history is split chronologically: first TRAIN_FRACTION = analysis/training, the rest = out-of-sample (OOS), cut into 3 folds
  * the candidate must beat the baseline OOS by a margin, in >=2 of 3 folds, with a day-block bootstrap p-value below a
    Bonferroni-adjusted alpha (adjusted for how many experiments have already looked at this OOS window), must keep enough
    trades, and must not breach the drawdown limit. Anything else is REJECTED and recorded as such.
Passing here only makes a candidate `backtest_validated`. It is promoted to baseline only after the forward test (engine.py).
"""
import hashlib
import json
from collections import defaultdict

from learning import family, stats
from learning.criteria import classify
from learning.safety import SessionSimulator
from trade_stats import summarize

TRAIN_FRACTION = 0.6
FOLDS = 3
MIN_OOS_TRADES = 60
MIN_RETENTION = 0.4
MARGIN = 0.02
ALPHA = 0.05
RESTRICTIVE = ("blocked_hours_utc", "blocked_regimes", "blocked_assets", "direction", "min_speed", "max_efficiency", "max_adx")


class ExperimentRefused(Exception):
    pass


def split_points(span, train_fraction=TRAIN_FRACTION, folds=FOLDS):
    lo, hi = span
    cut = int(lo + (hi - lo) * train_fraction)
    step = (hi - cut) / folds
    return cut, [int(cut + step * k) for k in range(folds + 1)]


def window_id(cut, hi):
    return hashlib.sha256(json.dumps([cut // 86400, hi // 86400]).encode()).hexdigest()[:10]


def _daily(trades_, payout):
    days = defaultdict(lambda: [0.0, 0])
    for t in trades_:
        d = days[t["day"]]
        d[0] += stats.pnl_of(t["result"], payout)
        d[1] += 1
    return {k: tuple(v) for k, v in days.items()}



def sessions(trades_, payout):
    """Replay each UTC day through the owner's execution stops ($1 stake, -$20 / +$30 stops, 200-trade cap, no martingale)."""
    sim = SessionSimulator(payout)
    days = defaultdict(list)
    for t in sorted(trades_, key=lambda t: t["ts"]):
        days[t["day"]].append(t["result"])
    res = [sim.run(v) for v in days.values()]
    if not res:
        return {"days": 0}
    return {"days": len(res), "avg_net": round(sum(r.net for r in res) / len(res), 3),
            "loss_limit_days": sum(1 for r in res if r.stop == "daily_loss_limit"),
            "profit_stop_days": sum(1 for r in res if r.stop == "profit_stop"),
            "cap_days": sum(1 for r in res if r.stop == "trade_cap")}


def run_experiment(baseline_params, candidate_params, data, criteria, prior_tests_in_window=0, cache=None, resamples=2000):
    """Return the full, JSON-serialisable experiment record (verdict + every gate with its numbers)."""
    base, cand = family.full_params(baseline_params), family.full_params(candidate_params)
    changed = family.differing_keys(base, cand)
    if len(changed) != 1:
        raise ExperimentRefused(f"exactly one variable must differ, found {changed}")
    param = changed[0]
    if isinstance(base[param], list) and len(set(base[param]) ^ set(cand[param])) != 1:
        raise ExperimentRefused("a list filter may change by exactly one element")
    span = data.span()
    cut, edges = split_points(span)
    cache = cache if cache is not None else {}

    def trades_for(p):
        key = json.dumps(p, sort_keys=True)
        if key not in cache:
            cache[key] = family.trades(p, family.replay(p, data))
        return cache[key]

    tb, tc = trades_for(base), trades_for(cand)
    split = lambda ts, a, b: [t for t in ts if a <= t["ts"] < b]
    inf = span[1] + 10 ** 9
    res = {"param": param, "from": base[param], "to": cand[param], "data_span": list(span), "oos_start": cut,
           "window": window_id(cut, span[1])}
    for name, lo, hi in (("train", 0, cut), ("oos", cut, inf)):
        for label, ts in (("baseline", tb), ("candidate", tc)):
            sel = split(ts, lo, hi)
            res.setdefault(name, {})[label] = {"summary": summarize([t["result"] for t in sel], criteria.payout),
                                               "status": classify(summarize([t["result"] for t in sel], criteria.payout), criteria)[0]}
    ob, oc = split(tb, cut, inf), split(tc, cut, inf)
    delta, p_boot, lo_ci, hi_ci = stats.day_block_bootstrap_delta(_daily(oc, criteria.payout), _daily(ob, criteria.payout), resamples, seed=7)
    fold_deltas = []
    for k in range(FOLDS):
        fb, fc = split(tb, edges[k], edges[k + 1] if k < FOLDS - 1 else inf), split(tc, edges[k], edges[k + 1] if k < FOLDS - 1 else inf)
        eb = summarize([t["result"] for t in fb], criteria.payout)["expectancy"]
        ec = summarize([t["result"] for t in fc], criteria.payout)["expectancy"]
        fold_deltas.append(None if eb is None or ec is None else round(ec - eb, 4))
    alpha_adj = max(0.001, ALPHA / (1 + max(0, prior_tests_in_window)))
    so, sb = res["oos"]["candidate"]["summary"], res["oos"]["baseline"]["summary"]
    retention = (so["n"] / sb["n"]) if sb["n"] else 0.0
    positive_folds = sum(1 for d in fold_deltas if d is not None and d > 0)
    gates = {
        "min_oos_trades": {"value": so["n"], "need": MIN_OOS_TRADES, "pass": so["n"] >= MIN_OOS_TRADES},
        "retains_trades": {"value": round(retention, 3), "need": MIN_RETENTION,
                           "pass": param not in RESTRICTIVE or retention >= MIN_RETENTION},
        "oos_expectancy_gain": {"value": round(delta, 4), "need": MARGIN, "pass": delta >= MARGIN},
        "bootstrap_p": {"value": round(p_boot, 4), "need_below": round(alpha_adj, 4), "pass": p_boot < alpha_adj,
                        "ci95": [round(lo_ci, 4), round(hi_ci, 4)], "prior_tests_in_window": prior_tests_in_window},
        "consistent_folds": {"value": fold_deltas, "need": 2, "pass": positive_folds >= 2},
        "drawdown_ok": {"value": so["max_drawdown"], "need_below": criteria.max_drawdown_units * 2,
                        "pass": so["max_drawdown"] <= criteria.max_drawdown_units * 2},
    }
    tr_delta = (res["train"]["candidate"]["summary"]["expectancy"] or 0) - (res["train"]["baseline"]["summary"]["expectancy"] or 0)
    res.update({"gates": gates, "oos_delta_expectancy": round(delta, 4), "train_delta_expectancy": round(tr_delta, 4),
                "overfit_warning": tr_delta > 0 and delta < 0.25 * tr_delta,
                "luck_check_candidate_oos": stats.luck_assessment([t["result"] for t in oc], criteria.payout, n_tests=1 + prior_tests_in_window),
                "sessions_oos": {"baseline": sessions(ob, criteria.payout), "candidate": sessions(oc, criteria.payout)}})
    failed = [k for k, g in gates.items() if not g["pass"]]
    res["verdict"] = "BACKTEST_VALIDATED" if not failed else "REJECTED"
    res["failed_gates"] = failed
    return res


def forward_check(baseline_params, candidate_params, data, criteria, since_ts, min_trades=50, max_wait_trades=200):
    """True out-of-time confirmation on candles that arrived AFTER the candidate was validated."""
    out = {}
    for label, p in (("baseline", baseline_params), ("candidate", candidate_params)):
        pp = family.full_params(p)
        out[label] = [t for t in family.trades(pp, family.replay(pp, data, start_ts=since_ts)) if t["ts"] >= since_ts]
    sc, sb = (summarize([t["result"] for t in out[k]], criteria.payout) for k in ("candidate", "baseline"))
    if sc["n"] < min_trades:
        return {"verdict": "PENDING", "reason": f"{sc['n']} forward trades, need {min_trades}", "candidate": sc, "baseline": sb}
    be = sc["breakeven"]
    delta = (sc["expectancy"] or 0) - (sb["expectancy"] or 0)
    sess_c, sess_b = sessions(out["candidate"], criteria.payout), sessions(out["baseline"], criteria.payout)
    reasons = []
    if delta < 0:
        reasons.append(f"forward expectancy {sc['expectancy']:+.3f} is below the baseline's {sb['expectancy']:+.3f}")
    if sc["wilson_high"] < be:
        reasons.append(f"forward win-rate upper bound {sc['wilson_high']:.3f} below break-even {be:.3f}")
    if sess_c.get("days") and sess_b.get("days") and sess_c["loss_limit_days"] / sess_c["days"] > sess_b["loss_limit_days"] / sess_b["days"] + 0.10:
        reasons.append("candidate hits the daily loss limit on clearly more days than the baseline")
    info = {"delta_expectancy": round(delta, 4), "candidate": sc, "baseline": sb, "sessions": {"candidate": sess_c, "baseline": sess_b}}
    if reasons:
        return {"verdict": "REJECTED", "reasons": reasons, **info}
    if delta < MARGIN:
        if sc["n"] >= max_wait_trades:
            return {"verdict": "REJECTED", "reasons": [f"forward gain {delta:+.3f} stayed below the {MARGIN} margin after {sc['n']} trades"], **info}
        return {"verdict": "PENDING", "reason": f"forward gain {delta:+.3f} not yet above the {MARGIN} margin ({sc['n']} trades)", **info}
    return {"verdict": "FORWARD_VALIDATED", "reasons": [], **info}
