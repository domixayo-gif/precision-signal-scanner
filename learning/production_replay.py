"""Research-only replay of the exact production B/M/E/F scanner signal functions.

This module reports historical candle replay separately from broker-confirmed PRACTICE
results. It never changes the active strategy, expiry, overlay, or execution settings.
"""
import hashlib
import json
import math
import os
from collections import defaultdict

import backtest
from expiry_policy import TRADEABLE_EXPIRIES
from trade_stats import DEFAULT_PAYOUT, summarize

STRATEGIES = ("B", "M", "E", "F")


def validate_candles(candles):
    """Reject malformed, duplicate, unordered or gapped 1-minute source data."""
    if not isinstance(candles, list) or len(candles) < 2:
        return {"valid": False, "reason": "fewer than two candles", "count": len(candles or [])}
    seen = set()
    previous = None
    for index, candle in enumerate(candles):
        try:
            stamp = int(candle["from"])
            o, h, low, close = (float(candle[k]) for k in ("open", "high", "low", "close"))
        except (KeyError, TypeError, ValueError, OverflowError):
            return {"valid": False, "reason": f"malformed candle at row {index}", "count": len(candles)}
        if stamp in seen:
            return {"valid": False, "reason": f"duplicate candle timestamp {stamp}", "count": len(candles)}
        if previous is not None and stamp <= previous:
            return {"valid": False, "reason": f"timestamps are not strictly increasing at {stamp}", "count": len(candles)}
        if previous is not None and stamp - previous != 60:
            return {"valid": False, "reason": f"missing 1-minute candle between {previous} and {stamp}", "count": len(candles)}
        if not all(math.isfinite(x) and x > 0 for x in (o, h, low, close)):
            return {"valid": False, "reason": f"non-positive or non-finite OHLC at {stamp}", "count": len(candles)}
        if h < max(o, close, low) or low > min(o, close, h):
            return {"valid": False, "reason": f"invalid OHLC range at {stamp}", "count": len(candles)}
        seen.add(stamp)
        previous = stamp
    return {"valid": True, "reason": "", "count": len(candles),
            "start_ts": int(candles[0]["from"]), "end_ts": int(candles[-1]["from"]),
            "sha256": hashlib.sha256(json.dumps(candles, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


def market_type(asset):
    return "OTC" if str(asset).upper().endswith("-OTC") else "REGULAR"


def replay_production(data, payout=DEFAULT_PAYOUT):
    """Replay every executable production strategy on identical valid asset histories."""
    valid, rejected = {}, {}
    for asset, candles in sorted(data.candles.items()):
        check = validate_candles(candles)
        if check["valid"]:
            valid[asset] = check
        else:
            rejected[asset] = check["reason"]

    all_signals = {strategy: [] for strategy in STRATEGIES}
    for strategy in STRATEGIES:
        for asset, candles in sorted(data.candles.items()):
            if asset not in valid:
                continue
            all_signals[strategy].extend(backtest.replay(strategy, asset, candles, expiries=TRADEABLE_EXPIRIES))

    report = {
        "schema": 1,
        "evidence_type": "historical_production_strategy_replay_not_broker_confirmed",
        "payout_assumption": payout,
        "entry_model": "next 1-minute candle open; 10-second timestamp offset; this is a causal approximation, not exact broker fill",
        "exposure_model": "one open trade per asset and at most three open trades per strategy/expiry",
        "valid_assets": valid,
        "rejected_assets": rejected,
        "strategies": {},
    }
    for strategy, signals in all_signals.items():
        observations = backtest.to_observations(signals, expiries=TRADEABLE_EXPIRIES, exposure=True)
        groups = defaultdict(list)
        for obs in observations:
            groups[(market_type(obs["asset"]), int(obs["expiry"]))].append(obs["result"])
        blocks = {}
        for (kind, expiry), results in sorted(groups.items()):
            blocks.setdefault(kind, {})[str(expiry)] = summarize(results, payout)
        report["strategies"][strategy] = {
            "signals_generated": len(signals),
            "observations_after_exposure": len(observations),
            "markets": blocks,
        }
    return report


def write_manifest(history_dir, manifest_path):
    """Write an immutable-input manifest (file SHA-256, range, row count, asset class)."""
    entries = []
    for filename in sorted(os.listdir(history_dir)):
        if not filename.lower().endswith(".csv"):
            continue
        path = os.path.join(history_dir, filename)
        candles = backtest.load_candles_csv(path)
        check = validate_candles(candles)
        entries.append({"file": filename, "asset": filename[:-4], "market": market_type(filename[:-4]),
                        "validation": check, "file_sha256": _file_hash(path)})
    payload = {"schema": 1, "files": entries}
    os.makedirs(os.path.dirname(os.path.abspath(manifest_path)), exist_ok=True)
    tmp = manifest_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=1, sort_keys=True)
    os.replace(tmp, manifest_path)
    return payload


def _file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
