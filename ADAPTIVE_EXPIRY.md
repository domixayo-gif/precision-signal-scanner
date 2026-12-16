# Adaptive timeframe & expiry system

**Status: measuring only. Every strategy still trades its original expiry (B 2m, M 1m, E 5m (signal-only), F 2m).**
No historical or live evidence exists yet that any other expiry is better, so none is used.

## What it does
1. **Describes market conditions** at each signal (`market_conditions.py`): speed, volatility (ATR%), trend strength
   (ADX), momentum, candle structure (body/wick), noise (efficiency ratio), and a coarse regime label such as
   `fast|clean`. It only reads candles that were already closed.
2. **Records every signal** (`signal_journal.py`): strategy, asset, direction, analysis timeframe, conditions,
   confidence, expiry chosen and why, trade order/outcome. It also measures, with **no extra broker calls and no
   orders**, what each signal *would have* done at 1, 2, 3, 5 and 6 minutes, using the real broker expiry rule and
   the candle that closes at that moment.
   Saved to `state/signal_journal.json` and, with a GitHub token, to `journal/<UTC-date>.json` on the `bot-state` branch.
   Limits: at most 40 signals per strategy per hour are journaled (Strategy M fires very often).
3. **Backtests** (`backtest.py`): replays historical 1-minute candles through the *unchanged* strategy code with no
   lookahead (entry = next candle open, exit = candle at the broker's expiry time, live exposure limits applied),
   and reports win rate, expectancy, payout, drawdown, per expiry and per regime, with a chronological
   train / out-of-sample split.
4. **Gates a non-default expiry on evidence** (`expiry_policy.py`): an expiry replaces the default only if, for that
   strategy and regime, it has >=100 training and >=50 later out-of-sample samples, positive expectancy in both,
   and beats the default by >=0.05 per $1 in both. A regime is skipped ("avoid") only if every tested expiry is
   confidently below break-even (95% interval). Evidence older than 45 days or malformed is ignored. Confidence scores
   are recorded but never choose an expiry. 6-minute expiry is measured but never traded (the broker's expiry table
   makes a nominal 6-minute order ambiguous and it is unverified).

The strategies' own timeframes and indicator logic are untouched; the system never switches a strategy to a
different analysis timeframe.

## Using it
```bash
# 1. get candles (read-only, PRACTICE; never run while the scanner uses the same login)
IQ_EMAIL=... IQ_PASSWORD=... python fetch_history.py --assets EURUSD-OTC,GBPUSD-OTC --days 14 --out history/
# 2. replay + report (+ optional evidence file for you to review)
python backtest.py --csv-dir history --strategies E,F,B,M --out backtest_report.json --evidence-out expiry_evidence.json
```
Only commit `expiry_evidence.json` to `main` after you have read it. Committing it restarts the scanner
(it is in the workflow's path list). Delete the file, or set `ADAPTIVE_EXPIRY=off`, to go back to defaults.

## Limits you should know
- Backtest quality equals the data quality. OTC prices are broker-synthetic and may not behave like real FX.
- Payout is an assumption (default 0.83, observed on the demo account); the real payout varies by asset/time.
- Entry price in backtests is the next candle's open, live entry is ~10-60 s later.
- Many (regime x expiry) comparisons are made, so the gates are deliberately strict.
