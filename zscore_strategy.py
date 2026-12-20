"""Experimental Z-Score Reversion candidate (SIGNAL-ONLY; not wired into scanner.py).

This is not the active live Strategy E. The scanner's Strategy E is the EMA Precision Pullback.
This archived research candidate has weak, execution-sensitive evidence and must not be promoted
or used for ordinary demo/real orders without a separate validated PR.

Rule (CALL/PUT against an extreme): on the latest CLOSED 1-minute candle, compute
    z = (close - mean(last 15 closes)) / sample_std(last 15 closes)
z >= +3.0 -> PUT (price stretched far above its recent mean, expect a snap back)
z <= -3.0 -> CALL
One market-condition gate: no trade when the market is "slow" (mean 5-candle move < 0.6 ATR14). Reversion was weakest there
in every one of the three tested eras. Nothing else: no trend filter, no indicator stacking. Parameters (15 candles, 3.0 sigma, 5-minute expiry) were chosen
on 2003-05 and 2012-14 EURUSD 1-minute data ONLY, then run once on a held-out 2020-22 period (see STRATEGY_E.md).

Evidence level: weak. Holdout win rate ~56% at a ~10 s entry delay, ~54.7% (no edge) at ~30 s, below that at 60 s,
against a ~54.6% break-even at an 83% payout. Real forex, not IQ Option OTC prices. Treat as UNVALIDATED.
"""
from math import isfinite, sqrt

from market_conditions import describe_conditions

LOOKBACK = 15
Z_THRESHOLD = 3.0
DEFAULT_EXPIRY_MINUTES = 5
MIN_CANDLES = 41            # market_conditions needs 40 closed candles to judge market speed


def zscore(closes):
    """(last - mean) / sample standard deviation of `closes`; None if undefined (flat/short/non-finite)."""
    n = len(closes)
    if n < 3:
        return None
    mean = sum(closes) / n
    var = sum((x - mean) ** 2 for x in closes) / (n - 1)
    if not isfinite(var) or var <= 0:
        return None
    return (closes[-1] - mean) / sqrt(var)


def calculate_signal(asset, candles, candle_seconds=60, candles_5m=None):
    """candles: closed candles, oldest -> newest (dicts with open/high/low/close/from). Returns (signal|None, reason).

    `candles_5m` is accepted for scanner compatibility and ignored. Uses only the last LOOKBACK closed candles.
    """
    if not isinstance(candles, list) or len(candles) < MIN_CANDLES:
        return None, f"insufficient closed candles (need {MIN_CANDLES})"
    window = candles[-LOOKBACK:]
    try:
        closes, previous = [], None
        for candle in window:
            if not isinstance(candle, dict) or any(k not in candle for k in ("open", "high", "low", "close", "from")):
                return None, "invalid candle data"
            close, stamp = float(candle["close"]), int(float(candle["from"]))
            if not isfinite(close) or close <= 0:
                return None, "invalid candle data"
            if previous is not None and stamp - previous != int(candle_seconds):
                return None, "gap or disorder in the z-score window"
            closes.append(close)
            previous = stamp
        candle_time = previous + int(candle_seconds)
    except (TypeError, ValueError, OverflowError):
        return None, "invalid candle data"
    z = zscore(closes)
    if z is None:
        return None, "flat or undefined price window"
    if abs(z) < Z_THRESHOLD:
        return None, f"z-score {z:+.2f} inside ±{Z_THRESHOLD}"
    conditions = describe_conditions(candles)
    if not conditions:
        return None, "market conditions unavailable"
    if conditions["tempo"] == "slow":
        return None, f"slow market (speed {conditions['speed']:.2f} ATR): no trade"
    mean = sum(closes) / len(closes)
    return {
        "asset": str(asset), "direction": "put" if z > 0 else "call", "score": 0,
        "zscore": round(z, 3), "mean": mean, "price": closes[-1], "lookback": LOOKBACK,
        "threshold": Z_THRESHOLD, "candle_time": candle_time,
        "expiry_minutes": DEFAULT_EXPIRY_MINUTES, "signal_only": True,
        "tempo": conditions["tempo"], "speed": conditions["speed"],
    }, ""
