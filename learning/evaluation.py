"""Performance evaluation: metrics by market condition, deterioration detection, luck-vs-skill."""
from collections import defaultdict

from learning import stats
from learning.criteria import classify
from trade_stats import breakeven_win_rate, summarize

DIMENSIONS = ("regime", "asset", "hour", "direction", "expiry", "tempo", "quality", "trend")


def _dim(obs, name):
    if name in ("regime", "asset", "direction", "expiry"):
        return obs.get(name)
    if name == "hour":
        return obs.get("hour")
    return (obs.get("conditions") or {}).get(name)


def results_of(observations):
    return [o["result"] for o in sorted(observations, key=lambda o: (o["ts"], o["id"]))]


def breakdown(observations, payout, dimensions=DIMENSIONS):
    """Summaries of the same trades split by each market dimension."""
    out = {}
    for name in dimensions:
        groups = defaultdict(list)
        for o in observations:
            key = _dim(o, name)
            if key not in (None, ""):
                groups[str(key)].append(o)
        out[name] = {k: summarize(results_of(v), payout) for k, v in sorted(groups.items())}
    return out


def evaluate(observations, criteria, n_tests=1):
    rs = results_of(observations)
    s = summarize(rs, criteria.payout)
    status, reasons = classify(s, criteria)
    return {"summary": s, "status": status, "reasons": reasons, "luck": stats.luck_assessment(rs, criteria.payout, n_tests)}


def detect_deterioration(observations, criteria):
    """Compare the most recent trades with the earlier reference record. Never needs a human to define 'bad'."""
    rs = results_of(observations)
    w, ref_min = criteria.recent_window, criteria.reference_min
    be = breakeven_win_rate(criteria.payout)
    if len(rs) < w + ref_min:
        return {"status": "INSUFFICIENT_DATA", "reasons": [f"need {w + ref_min} trades, have {len(rs)}"]}
    recent, ref = rs[-w:], rs[:-w]
    rw = sum(1 for r in recent if r == "win"); rn = sum(1 for r in recent if r in ("win", "loss"))
    fw = sum(1 for r in ref if r == "win"); fn = sum(1 for r in ref if r in ("win", "loss"))
    reasons = []
    p_drop = stats.two_proportion_p_less(rw, rn, fw, fn)
    if p_drop < criteria.deterioration_alpha:
        reasons.append(f"recent win rate {rw / rn:.3f} is significantly below its history {fw / fn:.3f} (p={p_drop:.3f})")
    lo, hi = stats.wilson_interval(rw, rn)
    below_be = hi < be
    if below_be:
        reasons.append(f"recent win-rate upper bound {hi:.3f} is below break-even {be:.3f}")
    alarm, cs = stats.cusum_decline(recent, target=max(fw / fn, be), slack=0.05, limit=4.0)
    if alarm:
        reasons.append(f"CUSUM drift alarm ({cs})")
    status = "DETERIORATING" if (below_be or (p_drop < criteria.deterioration_alpha and alarm)) else "WATCH" if reasons else "HEALTHY"
    return {"status": status, "reasons": reasons, "recent": summarize(recent, criteria.payout),
            "reference": summarize(ref, criteria.payout), "p_drop": round(p_drop, 4), "cusum": cs}
