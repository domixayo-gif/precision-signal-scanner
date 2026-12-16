"""Hypothesis generation: loss-analysis leads, systematic exploration of alternatives, and externally supplied proposals.

A hypothesis is ONE parameter change to the current baseline plus a written rationale. Three sources:
  * loss_analysis - leads from analysis.py (e.g. 'block the hour where it loses')
  * exploration   - alternative indicators / entry conditions / filters / expiry methods, one at a time
  * external      - proposals dropped into proposals.json by a human or an LLM agent (same validation, same gates)
Already-tested (parent, parameter, value) combinations are skipped: the knowledge base remembers every experiment.
"""
import hashlib
import json
import os

from learning.family import differing_keys, full_params
from learning.safety import SESSIONS, SafetyViolation, validate_params

EXPLORATION = {
    "entry_mode": ("rsi", "band_reversal"),
    "z_threshold": (2.5, 3.5),
    "lookback": (10, 20, 25),
    "expiry": (1, 2, 3),
    "direction": ("call", "put"),
    "max_efficiency": (0.4, 0.3),
    "max_adx": (30.0, 25.0),
    "min_speed": (0.8, 1.0),
    "rsi_extreme": (10.0, 20.0),
}


def hypothesis_id(parent_id, param, value):
    return hashlib.sha256(json.dumps([parent_id, param, value], sort_keys=True).encode()).hexdigest()[:12]


def _make(parent, param, value, rationale, source, baseline_params):
    cand = dict(baseline_params)
    cand[param] = value
    cand = full_params(cand)
    changed = differing_keys(baseline_params, cand)
    if changed != [param]:
        return None
    if isinstance(baseline_params[param], list):          # list filters change by exactly one element
        if len(set(baseline_params[param]) ^ set(cand[param])) != 1:
            return None
    return {"id": hypothesis_id(parent, param, cand[param]), "parent": parent, "param": param, "value": cand[param],
            "rationale": rationale, "source": source, "candidate_params": cand}


def generate(parent_id, baseline_params, analysis, tested, proposals=(), limit=6):
    """Return up to `limit` new hypotheses, loss-analysis leads first, then external, then exploration."""
    baseline_params = full_params(baseline_params)
    out, seen = [], set()

    def add(h):
        if h and h["id"] not in tested and h["id"] not in seen and h["candidate_params"] != baseline_params:
            seen.add(h["id"])
            out.append(h)

    for f in (analysis or {}).get("losing_buckets", []):
        if f["dimension"] == "direction":
            param, value = "direction", "put" if f["value"] == "call" else "call"
        elif f["dimension"] == "regime":
            param, value = "blocked_regimes", sorted(set(baseline_params["blocked_regimes"]) | {f["value"]})
        elif f["dimension"] == "session":
            param, value = "blocked_sessions", sorted(set(baseline_params["blocked_sessions"]) | {f["value"]})
        elif f["dimension"] == "asset":
            param, value = "blocked_assets", sorted(set(baseline_params["blocked_assets"]) | {f["value"]})
        else:
            param, value = "blocked_hours_utc", sorted(set(baseline_params["blocked_hours_utc"]) | {int(f["value"])})
        add(_make(parent_id, param, value, f"{f['dimension']}={f['value']} won {f['win_rate']:.1%} over {f['n']} training trades "
                  f"(net {f['net_units']:+} units, p={f['p_below_breakeven']} of being this bad at break-even)", "loss_analysis", baseline_params))
    for f in (analysis or {}).get("threshold_leads", [])[:3]:
        add(_make(parent_id, f["param"], f["value"], f"trades with {f['feature']} beyond {f['value']} won {f['dropped_win_rate']:.1%} "
                  f"({f['dropped']} training trades, {f['net_units_removed']:+} units)", "loss_analysis", baseline_params))
    for p in proposals:
        try:
            validate_params({p["param"]: p["value"]})
            add(_make(parent_id, p["param"], p["value"], str(p.get("rationale", "external proposal"))[:300], "external", baseline_params))
        except (SafetyViolation, KeyError, TypeError):
            continue
    for param, values in EXPLORATION.items():
        for v in values:
            add(_make(parent_id, param, v, f"exploration: try {param}={v} (alternative to {baseline_params.get(param)})", "exploration", baseline_params))
    for sess in SESSIONS:
        add(_make(parent_id, "blocked_sessions", sorted(set(baseline_params["blocked_sessions"]) | {sess}),
                  f"exploration: stop trading the {sess} UTC session", "exploration", baseline_params))
    return out[:limit]


def load_proposals(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return [p for p in data if isinstance(p, dict) and "param" in p and "value" in p] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []
