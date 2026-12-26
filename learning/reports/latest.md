# Learning report 2026-12-26 13:46 UTC

- Ledger: intact (head `13c5cdc2a30a72c8`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2602 signals, 12940 outcomes, 279 live trades (59 new live signals this cycle, 2543 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1731 trades, win rate 50.3% (95% range 47.9%-52.7%, break-even 54.6%), expectancy -0.079/trade, net -136.4 units, profit factor 0.84, max drawdown 146.6 units
- Status FAILING; deterioration HEALTHY

