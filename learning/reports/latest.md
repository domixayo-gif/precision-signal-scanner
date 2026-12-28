# Learning report 2026-12-28 12:25 UTC

- Ledger: intact (head `baacf084604080cd`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2648 signals, 13170 outcomes, 280 live trades (42 new live signals this cycle, 2606 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1777 trades, win rate 50.2% (95% range 47.9%-52.6%, break-even 54.6%), expectancy -0.080/trade, net -142.1 units, profit factor 0.838, max drawdown 158.27 units
- Status FAILING; deterioration HEALTHY

