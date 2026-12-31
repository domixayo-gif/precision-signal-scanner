# Learning report 2026-12-31 15:45 UTC

- Ledger: intact (head `2f9d6a69ad859fef`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2856 signals, 14752 outcomes, 375 live trades (52 new live signals this cycle, 2804 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1985 trades, win rate 49.9% (95% range 47.7%-52.1%, break-even 54.6%), expectancy -0.085/trade, net -169.6 units, profit factor 0.827, max drawdown 183.78 units
- Status FAILING; deterioration DETERIORATING

