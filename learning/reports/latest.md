# Learning report 2026-12-25 05:13 UTC

- Ledger: intact (head `e38a5ce6a14e51db`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 1677 signals, 8317 outcomes, 278 live trades (243 new live signals this cycle, 1434 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 806 trades, win rate 48.7% (95% range 45.3%-52.2%, break-even 54.6%), expectancy -0.106/trade, net -85.6 units, profit factor 0.789, max drawdown 105.83 units
- Status FAILING; deterioration HEALTHY

