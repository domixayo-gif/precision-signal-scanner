"""Market-condition description for the adaptive expiry system.

Every function here is CAUSAL: it receives only candles that were already
closed when the signal was produced and never looks at anything later.
The labels are descriptive buckets; they do NOT decide anything by
themselves. Whether a bucket is good or bad for a strategy/expiry is decided
only by measured evidence (see expiry_policy.py / backtest.py).
"""
from math import isfinite

from ema_strategy import adx as _adx, atr as _atr

WINDOW = 20          # candles used for efficiency / speed / structure
MIN_CANDLES = 40     # below this the conditions are reported as unavailable


def _f(candle, key):
    return float(candle[key])


def efficiency_ratio(candles, period=WINDOW):
    """Kaufman efficiency ratio: net move / total path (1 = clean trend, 0 = pure noise)."""
    if len(candles) < period + 1:
        return None
    closes = [_f(c, "close") for c in candles[-(period + 1):]]
    path = sum(abs(closes[i] - closes[i - 1]) for i in range(1, len(closes)))
    if path <= 0:
        return None
    return abs(closes[-1] - closes[0]) / path


def describe_conditions(closed_1m, closed_5m=None):
    """Return a flat dict of numeric features plus coarse labels, or {} if unavailable."""
    try:
        if not isinstance(closed_1m, list) or len(closed_1m) < MIN_CANDLES:
            return {}
        atr = _atr(closed_1m, 14)
        adx = _adx(closed_1m, 14)
        er = efficiency_ratio(closed_1m)
        if atr is None or adx is None or er is None:
            return {}
        last = closed_1m[-1]
        price = _f(last, "close")
        recent = closed_1m[-5:]
        closes = [_f(c, "close") for c in closed_1m[-6:]]
        speed = (sum(abs(closes[i] - closes[i - 1]) for i in range(1, len(closes))) / 5.0) / atr
        momentum = (closes[-1] - closes[0]) / atr          # signed, in ATRs over 5 candles
        bodies, wicks = [], []
        for c in recent:
            rng = _f(c, "high") - _f(c, "low")
            if rng > 0:
                body = abs(_f(c, "close") - _f(c, "open"))
                bodies.append(body / rng)
                wicks.append(1.0 - body / rng)
        body_ratio = sum(bodies) / len(bodies) if bodies else 0.0
        out = {
            "atr_pct": round(atr / price * 100.0, 5),
            "adx14": round(adx, 2),
            "efficiency": round(er, 3),
            "speed": round(speed, 3),
            "momentum_atr": round(momentum, 3),
            "body_ratio": round(body_ratio, 3),
            "wick_ratio": round(1.0 - body_ratio, 3) if bodies else 1.0,
        }
        if closed_5m and len(closed_5m) >= 20:
            er5 = efficiency_ratio(closed_5m)
            if er5 is not None:
                out["efficiency_5m"] = round(er5, 3)
        if not all(isfinite(v) for v in out.values()):
            return {}
        out["tempo"] = "fast" if speed >= 1.0 else ("slow" if speed < 0.6 else "normal")
        out["quality"] = "clean" if er >= 0.40 else ("choppy" if er < 0.20 else "mixed")
        out["trend"] = "strong" if adx >= 30 else ("weak" if adx < 20 else "moderate")
        out["regime"] = f"{out['tempo']}|{out['quality']}"
        return out
    except (KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
        return {}


def confidence_score(conditions, direction):
    """0..1 descriptive score. It is RECORDED for later analysis and is never used to pick an expiry."""
    if not conditions:
        return 0.0
    sign = 1.0 if direction == "call" else -1.0
    aligned = max(0.0, min(1.0, sign * conditions.get("momentum_atr", 0.0) / 2.0))
    trend = max(0.0, min(1.0, (conditions.get("adx14", 0.0) - 15.0) / 25.0))
    clean = max(0.0, min(1.0, conditions.get("efficiency", 0.0) / 0.6))
    body = max(0.0, min(1.0, conditions.get("body_ratio", 0.0)))
    return round(0.3 * aligned + 0.25 * trend + 0.3 * clean + 0.15 * body, 3)
