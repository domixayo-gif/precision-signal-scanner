# Crypto spot backtest (buy and sell, long-only, real fees)

Data: Binance public 1-minute klines, BTCUSDT and ETHUSDT, 2021-01 to 2025-10, resampled to 5m/15m/1h/4h.
Costs: 0.1% fee plus 0.02% slippage per side (0.24% round trip). Entry at next bar open, exit at next bar open after the exit signal.
Periods: A = 2021-22, B = 2023-24, C = 2025. Reproduce: `download_data.sh` from research/strategy_e, then `python research/crypto_spot/spot_bt.py` (writes spot_grid.csv).

## What was tested
432 coin/timeframe/rule/parameter combinations: RSI mean reversion (2/3/5 period), Donchian breakout, EMA cross, buy-the-dip above the 200 SMA.

## Findings
1. **Fast strategies (5m/15m) all lose to fees.** Average net return per trade across the grid is negative; the binary-options RSI(3) edge
   does not survive a 0.24% round trip, because 5-minute moves are smaller than that.
2. **Only slow trend following (1h/4h) survives costs.** 9 of 432 combinations were net-positive in all three periods; all were 1h/4h, 8 of the 9 on ETH.
   With 432 combinations tried, a few passing by luck is expected, so the grid is a search, not a proof.
3. **Chosen rule (not tuned, the classic one): 4h EMA(50) crossing above EMA(200) = buy, below = sell.** Net of costs:

| Coin | Trades | Win rate | Median trade | Compounded A (2021-22) | B (2023-24) | C (2025) |
|---|---|---|---|---|---|---|
| BTC | 27 | 44% | -2.7% | -2.9% | +310% | +8.5% |
| ETH | 34 | 35% | -3.8% | +40% | +32% | +54% |

   Most trades lose small; a handful of large trends make the profit (best trade +60% BTC, +70% ETH). Two-thirds of BTC's total comes from the 2023-24 bull run.
   Buy and hold over the same periods: BTC -44% / +463% / +16%; ETH +64% / +178% / +15%, with drawdowns of 26-79%.
4. **Verdict: promising but unproven.** About 60 trades in 5 years, mostly in one bull market, is not enough to claim an edge. It trades rarely
   (a few times a year per coin), so a forward paper test needs months, not days.
