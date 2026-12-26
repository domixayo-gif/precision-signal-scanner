"""Strategy E: Bollinger(20, 2) + RSI(14) mean reversion on closed 5-minute candles. UNPROVEN TEST.

Rule (the same one research/strategy_e backtests): on a just-closed 5-minute candle,
  CALL when close < lower Bollinger band (SMA20 - 2*std20) and RSI14 < 30,
  PUT  when close > upper Bollinger band (SMA20 + 2*std20) and RSI14 > 70.
std is the sample standard deviation (ddof=1); RSI14 is Wilder's smoothing started from the first close of the window.
Regular (non-OTC) FX pairs only: the 45-day IQ Option candle test found nothing on OTC pairs.
Pure Python, closed candles only, never connects to a broker.
"""
from math import isfinite, sqrt

BB_PERIOD, BB_STDEV = 20, 2.0
RSI_PERIOD, RSI_LOW, RSI_HIGH = 14, 30.0, 70.0
MIN_CANDLES_5M = 60          # RSI warm-up; the scanner supplies up to 100
CANDLE_SECONDS_5M = 300
CHECK_BARS = 30              # the most recent bars must be gap-free


def rsi_wilder(closes, period=RSI_PERIOD):
    """Wilder RSI via recursive smoothing seeded at the first difference (alpha = 1/period)."""
    if len(closes) < period + 1:
        return None
    alpha = 1.0 / period
    up = down = None
    for previous, current in zip(closes, closes[1:]):
        change = current - previous
        gain, loss = max(change, 0.0), max(-change, 0.0)
        if up is None:
            up, down = gain, loss
        else:
            up = alpha * gain + (1 - alpha) * up
            down = alpha * loss + (1 - alpha) * down
    if down == 0:
        return 100.0 if up > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + up / down)


def bollinger(closes, period=BB_PERIOD, width=BB_STDEV):
    if len(closes) < period:
        return None
    window = closes[-period:]
    mean = sum(window) / period
    variance = sum((value - mean) ** 2 for value in window) / (period - 1)
    spread = sqrt(variance)
    return mean, mean - width * spread, mean + width * spread


def calculate_signal(asset, candles_1m, candle_seconds, candles_5m):
    """Return (signal, reason). `candles_1m` is accepted for interface parity and not used."""
    name = str(asset or "")
    if name.upper().replace("-", "").replace("_", "").replace(" ", "").endswith("OTC"):
        return None, "OTC pair: Strategy E trades regular pairs only"
    if not isinstance(candles_5m, list) or len(candles_5m) < MIN_CANDLES_5M:
        return None, f"insufficient closed 5-minute candles (need {MIN_CANDLES_5M})"
    try:
        stamps = []
        for candle in candles_5m:
            values = [float(candle[key]) for key in ("open", "high", "low", "close")]
            if not all(isfinite(v) and v > 0 for v in values):
                return None, "invalid candle data"
            stamps.append(int(float(candle["from"])))
        if any(b <= a for a, b in zip(stamps, stamps[1:])):
            return None, "invalid or unordered candle timestamps"
        recent = stamps[-CHECK_BARS:]
        if any(b - a != CANDLE_SECONDS_5M for a, b in zip(recent, recent[1:])):
            return None, "gap in recent 5-minute candles"
        closes = [float(c["close"]) for c in candles_5m]
        bands = bollinger(closes)
        rsi_value = rsi_wilder(closes)
        if bands is None or rsi_value is None:
            return None, "indicators not warmed up"
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, "invalid candle data"
    mean, lower, upper = bands
    close = closes[-1]
    if close < lower and rsi_value < RSI_LOW:
        direction = "call"
    elif close > upper and rsi_value > RSI_HIGH:
        direction = "put"
    else:
        return None, "no Bollinger-band extreme with RSI confirmation"
    return {
        "asset": name, "direction": direction, "score": 0, "price": close,
        "bb_mid": mean, "bb_lower": lower, "bb_upper": upper, "rsi14": rsi_value,
        "candle_time": stamps[-1] + CANDLE_SECONDS_5M,
        "source": "Bollinger(20,2)+RSI14 reversion on closed 5-minute candle (UNPROVEN TEST)",
    }, ""
