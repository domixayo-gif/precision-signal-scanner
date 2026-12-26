# Learning report 2026-12-26 03:22 UTC

- Ledger: intact (head `05b864452bbb28b5`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2305 signals, 11456 outcomes, 279 live trades (137 new live signals this cycle, 2168 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1434 trades, win rate 50.6% (95% range 48.0%-53.2%, break-even 54.6%), expectancy -0.074/trade, net -106.1 units, profit factor 0.849, max drawdown 123.5 units
- Status FAILING; deterioration HEALTHY

