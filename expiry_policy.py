"""Per-strategy expiry rules with an evidence gate.

The scanner NEVER picks a non-default expiry from a confidence score or a hunch.
A non-default expiry is used only when `expiry_evidence.json` (generated offline
by `build_evidence()` from backtests/journal data and reviewed/committed by the
owner) shows, for that strategy and market regime, a better expiry that:
  * has enough samples in BOTH the training period and a later out-of-sample period,
  * has positive expectancy in both periods, and
  * beats the strategy's existing default by a margin in both periods.
With no evidence (or stale/invalid evidence) the strategy's existing expiry is used.
Evidence can also mark a regime "avoid" (no trade) when every tested expiry is
confidently below break-even; without such evidence nothing is blocked.
"""
import json
import os
import time
from dataclasses import dataclass

from trade_stats import DEFAULT_PAYOUT, summarize, breakeven_win_rate, wilson_interval

# Expiries the bot may actually TRADE. 6 minutes is shadow-measured only: the broker's
# expiry table offers ~5.5 min or quarter-hour marks, so a nominal 6-minute order is ambiguous
# and has not been verified on the broker.
TRADEABLE_EXPIRIES = (1, 2, 3, 5)
SHADOW_EXPIRIES = (1, 2, 3, 5, 6)
# Strategy E (Bollinger+RSI) trades about 15 minutes, so its signals are also measured at the long expiries the broker
# maps to quarter-hour marks. Shadow-only: this never changes what E actually trades.
EXTRA_SHADOW_EXPIRIES = {"E": (10, 15, 20)}


def shadow_expiries_for(strategy, base=SHADOW_EXPIRIES):
    return tuple(sorted(set(base) | set(EXTRA_SHADOW_EXPIRIES.get(str(strategy).upper(), ()))))

# Existing safe configuration (identical to STRATEGY_SETTINGS in scanner.py).
DEFAULT_EXPIRY = {"B": 2, "M": 1, "E": 2, "F": 2}
# Candidate expiries each strategy may be evaluated at (its own tested range).
CANDIDATE_EXPIRIES = {"B": (2, 3, 5), "M": (1, 2, 3), "E": (2, 3, 5), "F": (2, 3, 5)}

MIN_TRAIN, MIN_TEST, MARGIN, TRAIN_FRACTION = 100, 50, 0.05, 0.6
MAX_EVIDENCE_AGE_DAYS = 45


@dataclass(frozen=True)
class ExpiryDecision:
    expiry: int
    reason: str
    avoid: bool = False
    regime: str = ""
    source: str = "default"   # "default" | "evidence"


def load_evidence(path=None):
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "expiry_evidence.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def decide_expiry(strategy, conditions, evidence, now=None):
    """Return the expiry decision for one signal. Never raises; falls back to the default."""
    strategy = str(strategy).upper()
    default = DEFAULT_EXPIRY.get(strategy, 2)
    regime = (conditions or {}).get("regime", "")
    if not evidence or evidence.get("schema") != 1:
        return ExpiryDecision(default, "no evidence file: strategy's existing expiry", regime=regime)
    try:
        age_days = ((now or time.time()) - float(evidence.get("generated_ts", 0))) / 86400.0
    except (TypeError, ValueError):
        age_days = 1e9
    if age_days > MAX_EVIDENCE_AGE_DAYS or age_days < -1:
        return ExpiryDecision(default, "evidence stale/invalid: strategy's existing expiry", regime=regime)
    block = (evidence.get("strategies") or {}).get(strategy) or {}
    selection = block.get("selection") or {}
    for key in ((regime,) if regime else ()) + ("*",):
        choice = selection.get(key)
        if not isinstance(choice, dict):
            continue
        if choice.get("avoid"):
            if key == "*":
                continue   # strategy-wide "below break-even" is reported for the owner; it never silently stops trading
            return ExpiryDecision(default, f"evidence: regime {key} confidently below break-even", True, regime, "evidence")
        expiry = choice.get("expiry")
        if (isinstance(expiry, int) and expiry in TRADEABLE_EXPIRIES
                and expiry in CANDIDATE_EXPIRIES.get(strategy, ())):
            if expiry == default:
                return ExpiryDecision(default, f"evidence confirms default for {key}", False, regime, "evidence")
            return ExpiryDecision(expiry, f"evidence: {expiry}m beats default {default}m in {key}", False, regime, "evidence")
    return ExpiryDecision(default, "insufficient evidence for this regime: strategy's existing expiry", regime=regime)


def _split(rows):
    """Chronological train/test split by signal time (no shuffling, no leakage)."""
    stamps = sorted({r["ts"] for r in rows})
    if len(stamps) < 2:
        return rows, []
    cut = stamps[min(len(stamps) - 1, max(1, int(len(stamps) * TRAIN_FRACTION)))]
    return [r for r in rows if r["ts"] < cut], [r for r in rows if r["ts"] >= cut]


def _stats(rows, payout):
    rows = sorted(rows, key=lambda r: r["ts"])
    return summarize([r["result"] for r in rows], payout)


def build_evidence(observations, payout=DEFAULT_PAYOUT, now=None,
                   min_train=MIN_TRAIN, min_test=MIN_TEST, margin=MARGIN):
    """observations: dicts {strategy, ts, regime, expiry, result('win'|'loss'|'draw')}.

    Returns the evidence document. A strategy/regime gets a non-default expiry ONLY when it
    passes every gate described in the module docstring.
    """
    be = breakeven_win_rate(payout)
    out = {"schema": 1, "generated_ts": float(now if now is not None else time.time()),
           "payout": payout, "breakeven": round(be, 4),
           "gates": {"min_train": min_train, "min_test": min_test, "margin": margin,
                     "train_fraction": TRAIN_FRACTION},
           "strategies": {}}
    for strategy in sorted({o["strategy"] for o in observations}):
        rows = [o for o in observations if o["strategy"] == strategy]
        train, test = _split(rows)
        default = DEFAULT_EXPIRY.get(strategy, 2)
        candidates = sorted(set(CANDIDATE_EXPIRIES.get(strategy, ())) | {default})
        regimes = sorted({o["regime"] for o in rows if o.get("regime")}) + ["*"]
        stats, selection = {}, {}
        for regime in regimes:
            in_regime = (lambda r: True) if regime == "*" else (lambda r, g=regime: r.get("regime") == g)
            per = {}
            for expiry in sorted(set(candidates) | set(SHADOW_EXPIRIES)):
                tr = [r for r in train if r["expiry"] == expiry and in_regime(r)]
                te = [r for r in test if r["expiry"] == expiry and in_regime(r)]
                if tr or te:
                    per[expiry] = {"train": _stats(tr, payout), "test": _stats(te, payout),
                                   "all": _stats(tr + te, payout)}
            stats[regime] = {str(k): v for k, v in per.items()}
            chosen = {"expiry": default, "why": "no candidate passed every gate"}
            base = per.get(default)
            best_score = None
            for expiry in candidates:
                if expiry == default or expiry not in TRADEABLE_EXPIRIES or expiry not in per or not base:
                    continue
                cand = per[expiry]
                ok = (cand["train"]["n"] >= min_train and cand["test"]["n"] >= min_test
                      and base["train"]["n"] >= min_train and base["test"]["n"] >= min_test
                      and cand["train"]["expectancy"] > 0 and cand["test"]["expectancy"] > 0
                      and cand["train"]["expectancy"] >= base["train"]["expectancy"] + margin
                      and cand["test"]["expectancy"] >= base["test"]["expectancy"] + margin)
                if ok:
                    score = min(cand["train"]["expectancy"], cand["test"]["expectancy"])
                    if best_score is None or score > best_score:
                        best_score, chosen = score, {"expiry": expiry, "why": "passed all gates",
                                                     "train_expectancy": cand["train"]["expectancy"],
                                                     "test_expectancy": cand["test"]["expectancy"]}
            # "avoid": every tradeable candidate has ample data and a win-rate ceiling below break-even
            avoid_ok = bool(per) and all(
                (e in per and per[e]["all"]["n"] >= min_train + min_test
                 and per[e]["all"]["wilson_high"] < be)
                for e in candidates)
            if avoid_ok:
                chosen = {"avoid": True, "why": "all tested expiries confidently below break-even"}
            selection[regime] = chosen
        out["strategies"][strategy] = {"default": default, "stats": stats, "selection": selection}
    return out
