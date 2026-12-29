# Learning report 2026-12-29 13:57 UTC

- Ledger: intact (head `e208aa6cfa5c33e8`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2697 signals, 13491 outcomes, 308 live trades (18 new live signals this cycle, 2679 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1826 trades, win rate 50.3% (95% range 48.0%-52.6%, break-even 54.6%), expectancy -0.079/trade, net -143.5 units, profit factor 0.84, max drawdown 158.27 units
- Status FAILING; deterioration HEALTHY

