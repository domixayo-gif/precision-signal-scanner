# Learning report 2026-12-25 23:34 UTC

- Ledger: intact (head `13d3da233f2ecafc`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2168 signals, 10771 outcomes, 279 live trades (108 new live signals this cycle, 2060 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1297 trades, win rate 50.3% (95% range 47.5%-53.0%, break-even 54.6%), expectancy -0.079/trade, net -102.7 units, profit factor 0.839, max drawdown 123.5 units
- Status FAILING; deterioration HEALTHY

