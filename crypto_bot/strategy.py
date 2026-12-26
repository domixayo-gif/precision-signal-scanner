"""Strategy: long-only 4-hour trend following, EMA(50) crossing above EMA(200) = buy, EMA(50) below EMA(200) = sell.

Chosen as the classic, untuned rule. In the 2021-2025 Binance backtest (net of 0.1% fee + 0.02% slippage per side) it was
profitable on BTC and ETH in all three periods, but with only 4-15 trades per period. UNPROVEN: see research/crypto_spot/RESULTS.md.
Signals use CLOSED bars only and act on the next bar's open price (here: the current price when the bot sees the closed bar).
"""
from __future__ import annotations

FAST, SLOW = 50, 200


def ema(values, span):
    k = 2.0 / (span + 1)
    out, e = [], None
    for v in values:
        e = v if e is None else e + k * (v - e)
        out.append(e)
    return out


def signal(closes, in_position):
    """Return 'buy', 'sell' or 'hold' from CLOSED 4h candle closes (oldest first)."""
    if len(closes) < SLOW + 2:
        return "hold"
    f, s = ema(closes, FAST), ema(closes, SLOW)
    if not in_position and f[-1] > s[-1] and f[-2] <= s[-2]:
        return "buy"
    if in_position and f[-1] < s[-1]:
        return "sell"
    return "hold"
