# Retired research: tournament z-score reversion (NO LONGER Strategy E; never traded)

> Strategy E is the EMA Precision Pullback again. This document and `zscore_strategy.py` are kept as research only and are not wired into the scanner.

Replaces the old "EMA Precision Pullback" Strategy E. The old E logic is gone from `scanner.py` (`ema_strategy.py` stays only
because Strategy F's EMA confluence check uses it). B, M and F are unchanged.

## Rule (`zscore_strategy.py`)
On the latest **closed** 1-minute candle: `z = (close - mean(last 15 closes)) / sample_std(last 15 closes)`.
`z >= +3.0` -> PUT, `z <= -3.0` -> CALL, else no signal. One market-condition gate: no trade in a **slow** market
(mean 5-candle move < 0.6 ATR14, from `market_conditions.py`). Default expiry 5 minutes. No trend filter, no indicator stack.

## It never places an order
`signal_only: true` in `STRATEGY_SETTINGS`. It scans, alerts (manual scan), and records every signal plus 1/2/3/5/6-minute shadow
outcomes in the signal journal. `START AUTO` is refused while E is selected, the scan never queues E signals, and
`execute_signal` refuses them again as a second guard. Reason: the evidence below is too weak to risk even demo trades on, and
its tournament staking (`tournament_policy.py`) is a separate offline module that is not connected to the bot.

## Evidence (real EURUSD 1-minute candles, `backtest.py`, 83% payout, break-even win rate 54.6%)
Parameters (15 candles, 3.0 sigma, 5 min) were chosen on 2003-05 + 2012-14 only; 2020-22 was run once as the holdout.
The "slow" gate was added after seeing that slow markets were the weakest in all three eras.

| Period | 5-minute expiry win rate | 95% interval | expectancy per $1 | signals |
|---|---|---|---|---|
| 2003-05 (dev) | 72.9% | 71.0-74.8% | +0.334 | 2,014 |
| 2012-14 (dev) | 55.1% | 53.2-57.1% | +0.009 | 2,553 |
| 2020-22 (HOLDOUT) | 57.1% | 54.5-59.8% | +0.045 | 1,375 |

Random-direction baseline on the same entries: ~49.9%. Honest reading: a small, **decaying** edge (73% -> 55% -> 57%), only just
above break-even in the two later eras, and highly sensitive to entry delay (earlier test, no gate: ~56% at 10 s, ~54.7% at 30 s,
~52.8% at 60 s). Real forex, not IQ Option OTC prices; no spread or payout history; entry assumed at the next candle's open.

## What would let it trade
Only a committed, reviewed validation (>=100 journaled live-shadow signals per regime with positive expectancy at the real
payout and real latency, plus verified broker acceptance of 5-minute expiries) — and then your explicit decision to remove
`signal_only`. Tournament use additionally needs the tournament's own automation rules confirmed and an explicit spending authorization.
