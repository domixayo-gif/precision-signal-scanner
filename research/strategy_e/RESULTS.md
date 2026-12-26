# Strategy E research: classic 2010-2020 binary-options strategies, backtested

**Verdict: no strategy cleared break-even once realistic entry delay and payout are applied. Nothing was wired into the scanner.**

## Method
- Data: Binance public 1-minute klines (BTC, ETH, BNB, EUR vs USDT), 2021-01 to 2025-10. This is the only real intraday history reachable
  from the sandbox. It is NOT IQ Option's feed, and it has no FX majors or OTC assets.
- 33 classic signals (RSI 2/3/7/14 reversal, Bollinger reversion/breakout, Bollinger+RSI, Stochastic cross, Williams %R, MACD cross,
  EMA 5/20 cross, EMA20 pullback, engulfing, pin bar, 3-5 candle runs, Donchian breakout/fade), on 1m and 5m bars, 1/2/3/5 bar expiries. 792 combinations.
- Entry at the next bar open, exit at the close N bars later, ties refunded, payout 83% (break-even win rate 54.6%).
- Selection on 2021-22 (A), validation on 2023-24 (B), untouched final holdout 2025 (C).

## Findings
1. Average combination loses: EV about -6.4% per trade in all three periods. Win rate about 50%, as expected for a fair coin minus the house edge.
2. The best-looking results (EURUSDT breakouts, 60-68% wins, z>50) were an artifact. EURUSDT trades in whole 0.0001 ticks, 26-28% of
   trades end in exact ties, and dropping ties inflated the win rate. Counting ties properly the edge was smaller, and in 2025 it turned
   negative (-4% to -7%). Do not trade it.
3. A small, repeatable edge exists on BTC and ETH only: RSI(3) < 10 (or > 90) mean reversion on 5-minute bars, with a 200-bar SMA trend filter, 5-minute expiry.
   Entering the instant the signal bar closes: EV +4% to +7% per $1 on BTC (+4% to +5% on ETH), positive in 2021, 2022, 2023, 2024 and 2025. BNB shows none.
4. That edge disappears with execution delay (the reversion happens in the first minute):

   | Entry delay after signal bar close | BTC EV/trade | ETH EV/trade |
   |---|---|---|
   | 0 min | +6.3% | +4.9% |
   | 1 min | +1.9% | +0.5% |
   | 2 min | +1.4% | -0.3% |

   At an 80% payout, break-even rises to 55.6% and the 1-minute-delay EV is about 0% for BTC and -1% for ETH. The live bot enters 10-60 seconds after the candle closes.

## What this means in money
Even the best case is about +$0.05 per $1 trade, roughly 6 BTC/ETH signals per coin per day, so about $0.50 a day expected before delay costs, with
a standard deviation of about $10 per 100 trades. A result of "double $20" cannot be expected or shown from this, and a short run will be dominated by luck either way.

## Honest recommendation
- Do not deposit real money on the strength of this.
- If you want to keep testing, the only valid next step is a forward test on the PRACTICE account: BTC/ETH crypto assets, signal at 5-minute close, entry within
  about 10 seconds, 5-minute expiry, a few hundred trades, compared against the break-even rate of the payout actually shown by the broker.
- Reproduce: `research/strategy_e/download_data.sh`, then `python research/strategy_e/run_grid.py` (writes `grid_results.csv`).

## Addendum: finer entry-delay test (1-second data)
Eight month-long 1-second BTC/ETH files (2024-03, 2024-09, 2025-03, 2025-08), same RSI(3) 5m reversion, 5-minute expiry, about 880 trades per cell for the trend-filtered version.
EV per $1 at an 83% payout (the standard error is about +/-3.4 points, so these are not distinguishable from zero):

| Delay after 5m close | BTC trend | ETH trend |
|---|---|---|
| 0s | +6.3% | +7.6% |
| 10s | +1.5% | +4.2% |
| 30s | +3.7% | +0.6% |
| 60s | +3.2% | +2.0% |

At an 80% payout the same cells range from -1% to +5% (BTC) and -1% to +6% (ETH), so the sign depends on the broker's actual payout, which cannot be checked from here.
The sign is unproven. A forward test needs at least a few thousand trades to tell +2% from 0.
Script: `delay_1s.py` (needs 1s klines from the same Binance mirror, `.../klines/BTCUSDT/1s/`).

## Addendum 2: out-of-time test of the shipped Strategy E rule (fails)
After shipping, IQ's history was re-fetched back to 2026-10-27 (about 62 days). The extra 15 days (Oct 27 to Nov 11) were never used to choose the rule. `iq_out_of_time.py`, Bollinger(20,2)+RSI14 reversion, 5-minute candles, IQ's real expiry mapping, 15 s delay, 8 regular pairs, ties refunded, 83% payout:

| Window | Trades | Win rate | EV per $1 |
|---|---|---|---|
| Selection window (Nov 11 on) | 2,355 | 57.1% | +4.5% |
| Earlier, untouched window (Oct 27 to Nov 11) | 985 | 46.1% | -15.6% |
| Both together | 3,340 | about 53.9% | about -0.5% |

The rule makes money only in the period it was picked from. Treat it as regime-dependent and unproven; expected result of the combined sample is about zero or slightly negative. Same pattern for Bollinger 2.5 and reversion-only variants.
Strategies and variants examined in total for this decision: 33 rule families x 3 timeframes x 4-8 expiries on IQ data, a gradient-boosting model on crypto, and 792 crypto combinations.
