# Learning report 2026-12-29 21:32 UTC

- Ledger: intact (head `db7493358db18dd5`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2722 signals, 13689 outcomes, 320 live trades (25 new live signals this cycle, 2697 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1851 trades, win rate 50.2% (95% range 47.9%-52.5%, break-even 54.6%), expectancy -0.080/trade, net -148.4 units, profit factor 0.837, max drawdown 160.92 units
- Status FAILING; deterioration HEALTHY

