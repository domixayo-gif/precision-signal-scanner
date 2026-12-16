"""Loss analysis: find where and (statistically) why the strategy loses. Uses TRAINING data only.

Every finding is only a *lead*. It becomes a hypothesis, and a hypothesis changes nothing until it survives a controlled
out-of-sample experiment (experiments.py), so a finding that is itself a fluke costs a rejected experiment, not a bad strategy.
"""
from math import sqrt

from learning import stats
from learning.family import session_of
from trade_stats import breakeven_win_rate, summarize

MIN_BUCKET = 30
NUMERIC = ("speed", "efficiency", "adx14", "atr_pct", "body_ratio", "wick_ratio", "momentum_atr")
# numeric feature -> (parameter that can gate it, 'max'|'min')
GATE = {"efficiency": ("max_efficiency", "max"), "adx14": ("max_adx", "max"), "speed": ("min_speed", "min")}
GRID = {"max_efficiency": (0.25, 0.3, 0.35, 0.4, 0.5, 0.6), "max_adx": (20.0, 25.0, 30.0, 40.0, 50.0), "min_speed": (0.6, 0.8, 1.0, 1.2)}


def _pnl(rs, payout):
    return sum(stats.pnl_of(r, payout) for r in rs)


def bucket_findings(trades, payout, params):
    """Market conditions / assets / hours / directions that lose significantly more than break-even allows."""
    be = breakeven_win_rate(payout)
    out = []
    keyers = {"regime": lambda t: t["regime"], "asset": lambda t: t["asset"], "hour": lambda t: t["hour"], "session": lambda t: session_of(t["hour"]),
              "direction": lambda t: t["direction"]}
    for dim, key in keyers.items():
        groups = {}
        for t in trades:
            groups.setdefault(key(t), []).append(t["result"])
        for value, rs in groups.items():
            decided = [r for r in rs if r in ("win", "loss")]
            n, w = len(decided), sum(1 for r in decided if r == "win")
            if n < MIN_BUCKET or not value and value != 0:
                continue
            p_less = 1.0 - stats.binom_p_greater(w + 1, n, be) if w < n else 0.0   # P(X <= w | break-even)
            hi = stats.wilson_interval(w, n)[1]
            pnl = _pnl(rs, payout)
            if w / n < be and pnl < 0 and p_less <= 0.15:
                out.append({"kind": "bucket", "dimension": dim, "value": value, "n": n, "win_rate": round(w / n, 4),
                            "wilson_high": round(hi, 4), "net_units": round(pnl, 2), "p_below_breakeven": round(p_less, 4)})
    return sorted(out, key=lambda f: f["net_units"])


def _suggest(dimension, value, params):
    if dimension == "regime":
        return "blocked_regimes", sorted(set(params["blocked_regimes"]) | {str(value)})
    if dimension == "asset":
        return "blocked_assets", sorted(set(params["blocked_assets"]) | {str(value)})
    if dimension == "hour":
        return "blocked_hours_utc", sorted(set(params["blocked_hours_utc"]) | {int(value)})
    if dimension == "direction":
        return "direction", "put" if value == "call" else "call"
    return None, None


def threshold_findings(trades, payout, params):
    """For gateable numeric features, which cut-off (train data) would have removed more loss than win?"""
    findings = []
    base_net = _pnl([t["result"] for t in trades], payout)
    for feat, (param, side) in GATE.items():
        for cut in GRID[param]:
            if side == "max":
                dropped = [t for t in trades if (t["conditions"].get(feat) or 0) > cut]
                current = params[param]
                if cut >= current:
                    continue
            else:
                dropped = [t for t in trades if (t["conditions"].get(feat) or 0) < cut]
                if cut <= params[param]:
                    continue
            if len(dropped) < MIN_BUCKET:
                continue
            rs = [t["result"] for t in dropped]
            dec = [r for r in rs if r in ("win", "loss")]
            if not dec:
                continue
            wr = sum(1 for r in dec if r == "win") / len(dec)
            gain = -_pnl(rs, payout)
            if gain > 0:
                findings.append({"kind": "threshold", "feature": feat, "param": param, "value": cut, "dropped": len(dropped),
                                 "dropped_win_rate": round(wr, 4), "net_units_removed": round(-gain, 2),
                                 "baseline_net_units": round(base_net, 2)})
    return sorted(findings, key=lambda f: f["net_units_removed"])


def loser_vs_winner(trades):
    """Standardised mean differences (Cohen's d) of each numeric feature, losers minus winners. Descriptive only."""
    rows = []
    for feat in NUMERIC:
        w = [t["conditions"][feat] for t in trades if t["result"] == "win" and feat in t["conditions"]]
        l = [t["conditions"][feat] for t in trades if t["result"] == "loss" and feat in t["conditions"]]
        if len(w) < 20 or len(l) < 20:
            continue
        mw, ml = sum(w) / len(w), sum(l) / len(l)
        vw = sum((x - mw) ** 2 for x in w) / (len(w) - 1)
        vl = sum((x - ml) ** 2 for x in l) / (len(l) - 1)
        pooled = sqrt(((len(w) - 1) * vw + (len(l) - 1) * vl) / (len(w) + len(l) - 2)) or 1e-9
        rows.append({"feature": feat, "loser_mean": round(ml, 4), "winner_mean": round(mw, 4), "cohens_d": round((ml - mw) / pooled, 3)})
    return sorted(rows, key=lambda r: -abs(r["cohens_d"]))


def analyze(trades, payout, params):
    return {"summary": summarize([t["result"] for t in sorted(trades, key=lambda t: t["ts"])], payout),
            "losing_buckets": bucket_findings(trades, payout, params),
            "threshold_leads": threshold_findings(trades, payout, params),
            "loser_vs_winner": loser_vs_winner(trades)}
