"""Controlled self-improvement of the LIVE strategies (B, M, F) from their own journalled signals.

What it may change: a small, whitelisted set of RESTRICTIVE signal filters per strategy (blocked market regimes,
blocked UTC hours, blocked assets, a minimum confidence). A filter can only remove signals the strategy already produced;
it cannot create trades, change the stake, the expiry rules, the account, the broker login, or any risk limit.
(learning.safety.validate_live_filters rejects anything else by name and by range.)

Evidence: every signal the scanner finds is journalled with its market conditions and the outcome it WOULD have had at the
strategy's expiry (shadow outcome), whether or not it was traded or filtered. So a filter is always judged on unbiased data,
and a filtered signal keeps producing evidence, which is what makes automatic rollback possible.

Life cycle of one change (one filter element at a time):
    hypothesis (from training-set losses) -> pre-registered experiment -> backtest gates on a chronological
    out-of-sample window -> `backtest_validated` -> forward test on signals that arrived AFTER validation -> `promoted`
    -> continuous monitoring -> automatic `rolled_back` (baseline restored) if forward performance deteriorates.
Every step is a record in a hash-chained ledger (learning.ledger). Nothing here imports the broker or the scanner.
"""
import hashlib
import json
import os
import time
from collections import defaultdict

from learning import stats
from learning.ledger import Ledger, canonical
from learning.safety import SafetyViolation, validate_live_filters
from trade_stats import breakeven_win_rate, summarize

STRATEGIES = ("B", "M", "F")
DEFAULT_EXPIRY = {"B": 2, "M": 1, "F": 2}
PAYOUT = 0.83

TRAIN_FRACTION = 0.6
FOLDS = 3
MIN_OOS_KEPT = 40            # trades the filtered strategy must keep out-of-sample
MIN_RETAINED = 0.40          # ...and at least this share of the baseline's out-of-sample trades
MIN_REMOVED_OOS = 15         # the removed slice must be big enough to judge
MARGIN = 0.02                # required expectancy gain per trade
ALPHA = 0.05
MIN_BUCKET_TRAIN = 25        # a bucket needs this many training signals before it may be blamed
MIN_FORWARD_KEPT = 40
MIN_FORWARD_REMOVED = 15
FORWARD_P = 0.10
ROLLBACK_MIN_REMOVED = 30
ROLLBACK_MARGIN = 0.05
RETEST_GROWTH = 1.3
MAX_EXPERIMENTS = 4
CONFIDENCE_STEPS = (0.3, 0.4, 0.5, 0.6)


# ---------------------------------------------------------------- data
def observations(rows, strategy):
    """Signals of one strategy with their outcome at the strategy's own expiry, oldest first."""
    exp = str(DEFAULT_EXPIRY[strategy])
    out, seen = [], set()
    for r in rows:
        if r.get("strategy") != strategy or r.get("id") in seen:
            continue
        shadow = r.get("shadow") or {}
        res = shadow.get(exp)
        if isinstance(res, dict):
            res = res.get("result")
        if res not in ("win", "loss", "draw"):
            continue
        seen.add(r.get("id"))
        ts = int(r.get("ts") or 0)
        out.append({"id": r["id"], "ts": ts, "day": time.strftime("%Y-%m-%d", time.gmtime(ts)), "asset": str(r.get("asset", "")),
                    "regime": str(r.get("regime") or (r.get("conditions") or {}).get("regime", "")),
                    "hour": time.gmtime(ts).tm_hour, "confidence": float(r.get("confidence") or 0.0), "result": res})
    return sorted(out, key=lambda o: (o["ts"], o["id"]))


def load_rows(patterns):
    import glob
    rows = {}
    for pattern in patterns:
        for path in sorted(glob.glob(pattern)):
            try:
                with open(path, encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                continue
            for r in (data.get("rows") if isinstance(data, dict) else data) or []:
                if isinstance(r, dict) and r.get("id"):
                    rows[r["id"]] = r
    return list(rows.values())


def passes(params, o):
    if o["asset"] in params["blocked_assets"] or o["hour"] in params["blocked_hours_utc"] or o["regime"] in params["blocked_regimes"]:
        return False
    return o["confidence"] >= params["min_confidence"]


def pnl(o):
    return stats.pnl_of(o["result"], PAYOUT)


def day_table(obs):
    t = defaultdict(lambda: [0.0, 0])
    for o in obs:
        t[o["day"]][0] += pnl(o)
        t[o["day"]][1] += 1
    return {d: (v[0], v[1]) for d, v in t.items()}


def expectancy(obs):
    return sum(pnl(o) for o in obs) / len(obs) if obs else 0.0


def full_filters(overrides=None):
    base = {"blocked_regimes": [], "blocked_hours_utc": [], "blocked_assets": [], "min_confidence": 0.0}
    base.update(overrides or {})
    return validate_live_filters(base)


def version_id(strategy, params):
    return f"L{strategy}-{hashlib.sha256(canonical(params).encode()).hexdigest()[:10]}"


# ---------------------------------------------------------------- state (derived from the ledger)
class LiveState:
    def __init__(self, state_dir, strategy, clock=time.time):
        self.dir = os.path.join(state_dir, "live", strategy)
        self.strategy = strategy
        os.makedirs(self.dir, exist_ok=True)
        self.ledger = Ledger(os.path.join(self.dir, "ledger.jsonl"), clock=clock)

    def verify(self):
        return self.ledger.verify()

    def derive(self):
        versions, baseline, tested = {}, None, {}
        for rec in self.ledger.records():
            p = rec["payload"]
            if rec["type"] == "live_version":
                versions[p["id"]] = {"id": p["id"], "params": p["params"], "parent": p.get("parent"), "status": p["status"],
                                     "hypothesis": p.get("hypothesis"), "validated_ts": None, "promoted_ts": None}
            elif rec["type"] == "live_status" and p["id"] in versions:
                versions[p["id"]]["status"] = p["status"]
                if p["status"] == "backtest_validated":
                    versions[p["id"]]["validated_ts"] = p.get("evidence", {}).get("validated_at_ts")
                if p["status"] == "promoted":
                    versions[p["id"]]["promoted_ts"] = p.get("evidence", {}).get("promoted_at_ts")
            elif rec["type"] == "live_baseline":
                baseline = p["id"]
            elif rec["type"] == "live_experiment":
                h = p["hypothesis_id"]
                tested[h] = max(tested.get(h, 0), p.get("n_signals", 0))
        return {"versions": versions, "baseline": baseline, "tested": tested}

    def ensure_genesis(self):
        st = self.derive()
        if st["baseline"]:
            return st
        params = full_filters()
        vid = version_id(self.strategy, params)
        self.ledger.append("live_version", {"id": vid, "params": params, "parent": None, "status": "genesis",
                                            "hypothesis": "no learned filters: the strategy exactly as coded"})
        self.ledger.append("live_baseline", {"id": vid, "reason": "genesis"})
        return self.derive()

    def create(self, params, parent, hypothesis):
        vid = version_id(self.strategy, params)
        if vid not in self.derive()["versions"]:
            self.ledger.append("live_version", {"id": vid, "params": params, "parent": parent, "status": "candidate", "hypothesis": hypothesis})
        return vid

    def set_status(self, vid, status, evidence):
        self.ledger.append("live_status", {"id": vid, "status": status, "evidence": evidence})

    def set_baseline(self, vid, reason, rollback=False):
        self.ledger.append("live_baseline", {"id": vid, "reason": reason, "rollback": rollback})


# ---------------------------------------------------------------- statistics helpers
def compare(base_obs, cand_obs, resamples=1500):
    """Expectancy of candidate vs baseline (paired by day) plus the removed slice."""
    keep_ids = {o["id"] for o in cand_obs}
    removed = [o for o in base_obs if o["id"] not in keep_ids]
    delta, p, lo, hi = stats.day_block_bootstrap_delta(day_table(cand_obs), day_table(base_obs), resamples)
    return {"n_base": len(base_obs), "n_kept": len(cand_obs), "n_removed": len(removed),
            "exp_base": round(expectancy(base_obs), 4), "exp_kept": round(expectancy(cand_obs), 4),
            "exp_removed": round(expectancy(removed), 4), "delta": round(delta, 4), "p": round(p, 4),
            "ci": [round(lo, 4), round(hi, 4)]}


def fold_deltas(base_oos, cand_oos):
    keep = {o["id"] for o in cand_oos}
    out = []
    n = len(base_oos)
    for k in range(FOLDS):
        seg = base_oos[k * n // FOLDS:(k + 1) * n // FOLDS]
        kept = [o for o in seg if o["id"] in keep]
        out.append(round(expectancy(kept) - expectancy(seg), 4) if seg and kept else None)
    return out


# ---------------------------------------------------------------- hypotheses
def hypotheses(strategy, base_params, train, tested, n_signals):
    """Single-element additions to the baseline filters, worst-performing training buckets first."""
    be = breakeven_win_rate(PAYOUT)
    leads = []
    dims = (("blocked_regimes", "regime"), ("blocked_hours_utc", "hour"), ("blocked_assets", "asset"))
    for param, key in dims:
        groups = defaultdict(list)
        for o in train:
            groups[o[key]].append(o)
        for value, obs in groups.items():
            if value in base_params[param] or len(obs) < MIN_BUCKET_TRAIN:
                continue
            res = [o["result"] for o in obs]
            wins, losses = res.count("win"), res.count("loss")
            if wins + losses == 0:
                continue
            # only buckets whose win rate is clearly below break-even in TRAINING data
            if stats.wilson_interval(wins, wins + losses)[1] >= be:
                continue
            leads.append((expectancy(obs), param, value, len(obs)))
    leads.sort()
    out = []
    for exp, param, value, n in leads:
        hid = f"{strategy}:{param}+{value}"
        if hid in tested and n_signals < tested[hid] * RETEST_GROWTH:
            continue
        new = sorted(set(base_params[param]) | {value}) if param != "blocked_hours_utc" else sorted(set(base_params[param]) | {int(value)})
        out.append({"id": hid, "param": param, "value": value, "params": {**base_params, param: new},
                    "rationale": f"{n} training signals in {param.replace('blocked_', '')} '{value}' averaged {exp:+.3f} per trade"})
    for step in CONFIDENCE_STEPS:
        hid = f"{strategy}:min_confidence={step}"
        if step > base_params["min_confidence"] and not (hid in tested and n_signals < tested[hid] * RETEST_GROWTH):
            out.append({"id": hid, "param": "min_confidence", "value": step, "params": {**base_params, "min_confidence": step},
                        "rationale": f"test whether low-confidence signals (< {step}) are the losing ones"})
            break          # one confidence step per cycle
    return out


def load_proposals(path, strategy, base_params):
    """Optional ideas (e.g. from an LLM) in proposals_live.json. They go through the same whitelist and the same gates."""
    try:
        with open(path, encoding="utf-8") as handle:
            items = json.load(handle)
    except (OSError, ValueError):
        return []
    out = []
    for item in items if isinstance(items, list) else []:
        try:
            if item.get("strategy") != strategy:
                continue
            param, value = item["param"], item["value"]
            cand = full_filters({**base_params, param: (sorted(set(base_params[param]) | {value}) if isinstance(base_params.get(param), list) else value)})
        except (SafetyViolation, KeyError, TypeError, AttributeError, ValueError):
            continue
        diff = [k for k in cand if cand[k] != base_params[k]]
        if len(diff) == 1:
            out.append({"id": f"{strategy}:{diff[0]}:{value}", "param": diff[0], "value": value, "params": cand,
                        "rationale": str(item.get("rationale", "proposal"))[:200]})
    return out


# ---------------------------------------------------------------- the cycle for one strategy
def run_strategy(state_dir, strategy, rows, now, resamples=1500, max_experiments=MAX_EXPERIMENTS, proposals_path=None):
    ls = LiveState(state_dir, strategy, clock=lambda: now)
    ok, why = ls.verify()
    if not ok:
        return {"strategy": strategy, "aborted": f"ledger integrity check failed: {why}"}
    st = ls.ensure_genesis()
    obs = observations(rows, strategy)
    result = {"strategy": strategy, "signals": len(obs), "events": [], "experiments": []}
    base_id = st["baseline"]
    base_params = st["versions"][base_id]["params"]

    # 1) automatic rollback of a promoted baseline whose forward performance deteriorates
    v = st["versions"][base_id]
    if v["status"] == "promoted" and v["parent"] and v["promoted_ts"]:
        parent_params = st["versions"][v["parent"]]["params"]
        fwd = [o for o in obs if o["ts"] > v["promoted_ts"]]
        verdict = rollback_verdict(fwd, parent_params, base_params)
        result["monitor"] = verdict
        if verdict["rollback"]:
            ls.set_status(base_id, "rolled_back", {"reasons": verdict["reasons"], "numbers": verdict["numbers"]})
            ls.set_baseline(v["parent"], "AUTOMATIC ROLLBACK: " + "; ".join(verdict["reasons"]), rollback=True)
            result["events"].append({"rolled_back": base_id, "restored": v["parent"], "why": verdict["reasons"]})
            st = ls.derive()
            base_id = st["baseline"]
            base_params = st["versions"][base_id]["params"]

    base_obs = [o for o in obs if passes(base_params, o)]
    result["baseline"] = {"id": base_id, "params": base_params, "summary": summarize([o["result"] for o in base_obs], PAYOUT)}

    # 2) forward tests of already backtest-validated candidates (signals that arrived after validation only)
    promoted_now = False
    for vid, ver in sorted(st["versions"].items()):
        if ver["status"] != "backtest_validated" or ver["parent"] != base_id or promoted_now:
            continue
        fwd = [o for o in obs if o["ts"] > (ver["validated_ts"] or 0) and passes(base_params, o)]
        cand = [o for o in fwd if passes(ver["params"], o)]
        cmp_ = compare(fwd, cand, resamples)
        verdict = "PENDING"
        if cmp_["n_kept"] >= MIN_FORWARD_KEPT and cmp_["n_removed"] >= MIN_FORWARD_REMOVED:
            if cmp_["delta"] >= MARGIN and cmp_["p"] < FORWARD_P and cmp_["exp_removed"] < cmp_["exp_kept"]:
                verdict = "FORWARD_VALIDATED"
            elif cmp_["delta"] <= 0:
                verdict = "REJECTED"
        result["experiments"].append({"forward": vid, "verdict": verdict, **cmp_})
        if verdict == "REJECTED":
            ls.set_status(vid, "rejected", {"forward": cmp_})
            result["events"].append({"rejected_in_forward_test": vid})
        elif verdict == "FORWARD_VALIDATED":
            ls.set_status(vid, "promoted", {"forward": cmp_, "promoted_at_ts": int(now)})
            ls.set_baseline(vid, f"forward-validated: {cmp_['delta']:+.3f} expectancy per trade on unseen signals (p={cmp_['p']})")
            result["events"].append({"promoted": vid, "previous": base_id, "forward": cmp_})
            promoted_now = True
    if promoted_now:
        st = ls.derive()
        base_id = st["baseline"]
        base_params = st["versions"][base_id]["params"]
        base_obs = [o for o in obs if passes(base_params, o)]
        result["baseline"] = {"id": base_id, "params": base_params, "summary": summarize([o["result"] for o in base_obs], PAYOUT)}

    # 3) new hypotheses, one change each, judged against the current baseline on an out-of-sample window
    pending = [x for x in st["versions"].values() if x["status"] == "backtest_validated" and x["parent"] == base_id]
    if len(base_obs) >= 2 * MIN_OOS_KEPT and not pending:
        cut = base_obs[int(len(base_obs) * TRAIN_FRACTION)]["ts"]
        train = [o for o in base_obs if o["ts"] < cut]
        oos = [o for o in base_obs if o["ts"] >= cut]
        window = f"{strategy}:{cut}"
        prior = sum(1 for r in ls.ledger.records("live_experiment") if r["payload"].get("window") == window)
        todo = hypotheses(strategy, base_params, train, st["tested"], len(obs))
        todo += load_proposals(os.path.join(state_dir, "proposals_live.json"), strategy, base_params)
        for h in todo[:max_experiments]:
            try:
                cand_params = full_filters(h["params"])
            except SafetyViolation:
                continue
            existing = st["versions"].get(version_id(strategy, cand_params))
            if existing and existing["status"] != "candidate":
                continue            # this exact change was already judged (rejected / rolled back / promoted): never silently retried
            cand_oos = [o for o in oos if passes(cand_params, o)]
            cmp_ = compare(oos, cand_oos, resamples)
            alpha = ALPHA / (1 + prior)
            folds = fold_deltas(oos, cand_oos)
            gates = {
                "enough_oos_trades_kept": cmp_["n_kept"] >= MIN_OOS_KEPT,
                "retains_enough_trades": cmp_["n_kept"] >= MIN_RETAINED * max(1, cmp_["n_base"]),
                "removed_slice_large_enough": cmp_["n_removed"] >= MIN_REMOVED_OOS,
                "removed_slice_is_worse": cmp_["exp_removed"] < cmp_["exp_kept"],
                "gain_at_least_margin": cmp_["delta"] >= MARGIN,
                "significant_after_correction": cmp_["p"] < alpha,
                "positive_in_2_of_3_folds": sum(1 for f in folds if f is not None and f > 0) >= 2,
            }
            failed = [k for k, g in gates.items() if not g]
            verdict = "BACKTEST_VALIDATED" if not failed else "REJECTED"
            vid = ls.create(cand_params, base_id, {k: h[k] for k in ("id", "param", "value", "rationale")})
            ls.ledger.append("live_experiment", {"hypothesis_id": h["id"], "version": vid, "window": window, "n_signals": len(obs),
                                                 "alpha": round(alpha, 5), "gates": gates, "failed": failed, "verdict": verdict,
                                                 "numbers": cmp_, "folds": folds,
                                                 "design": {"train_fraction": TRAIN_FRACTION, "margin": MARGIN, "folds": FOLDS}})
            prior += 1
            if verdict == "BACKTEST_VALIDATED":
                ls.set_status(vid, "backtest_validated", {"validated_at_ts": obs[-1]["ts"], "oos": cmp_})
                result["events"].append({"backtest_validated": vid, "param": h["param"], "value": h["value"]})
                break      # one change at a time: it must clear its forward test before anything else is tried
            ls.set_status(vid, "rejected", {"failed_gates": failed})
            result["experiments"].append({"hypothesis": h["id"], "verdict": verdict, "failed": failed, **cmp_})
    elif pending:
        result["note"] = "waiting for the forward test of a validated candidate; no new experiment is started"
    else:
        result["note"] = f"only {len(base_obs)} usable signals (need {2 * MIN_OOS_KEPT}); no experiments yet"

    write_active(state_dir, strategy, ls)
    return result


def rollback_verdict(fwd, parent_params, params):
    """Monitor a promoted version against the version it replaced, using only signals after promotion."""
    parent_obs = [o for o in fwd if passes(parent_params, o)]
    kept = [o for o in parent_obs if passes(params, o)]
    removed = [o for o in parent_obs if not passes(params, o)]
    reasons, numbers = [], {"n_kept": len(kept), "n_removed": len(removed)}
    if len(removed) >= ROLLBACK_MIN_REMOVED and len(kept) >= MIN_FORWARD_KEPT:
        cmp_ = compare(parent_obs, kept, 1000)
        numbers.update(cmp_)
        if cmp_["exp_removed"] > cmp_["exp_kept"] + ROLLBACK_MARGIN and cmp_["delta"] < 0 and cmp_["p"] > 0.9:
            reasons.append(f"the filter now removes better signals ({cmp_['exp_removed']:+.3f}) than it keeps ({cmp_['exp_kept']:+.3f})")
        if cmp_["delta"] <= -MARGIN and cmp_["p"] > 0.9:
            reasons.append(f"forward expectancy is {cmp_['delta']:+.3f} per trade worse than the version it replaced")
    if len(kept) >= 100:
        res = [o["result"] for o in kept]
        w, l = res.count("win"), res.count("loss")
        if w + l and stats.wilson_interval(w, w + l)[1] < breakeven_win_rate(PAYOUT) and expectancy(kept) < expectancy(parent_obs) - MARGIN:
            reasons.append("kept signals are significantly below break-even and worse than before the change")
    return {"rollback": bool(reasons), "reasons": reasons, "numbers": numbers}


def write_active(state_dir, strategy, ls):
    """The only file the scanner reads: the verified baseline's filters (or none) plus the ledger head that vouches for them."""
    st = ls.derive()
    base = st["versions"][st["baseline"]]
    params = base["params"] if base["status"] == "promoted" else full_filters()
    path = os.path.join(state_dir, "live", "active_filters.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {"schema": 1, "strategies": {}}
    data["strategies"][strategy] = {"version": st["baseline"], "status": base["status"], "filters": params, "ledger_head": ls.ledger.head()}
    data["updated_ts"] = int(time.time())
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, sort_keys=True)
    os.replace(tmp, path)


def run_live_cycle(state_dir, journal_patterns, now=None, resamples=1500):
    now = float(now if now is not None else time.time())
    rows = load_rows(journal_patterns)
    out = {}
    for s in STRATEGIES:
        try:
            out[s] = run_strategy(state_dir, s, rows, now, resamples)
        except Exception as exc:       # a failed learning step never touches trading
            out[s] = {"strategy": s, "aborted": f"error: {exc!r}"}
    return out
