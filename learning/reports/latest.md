# Learning report 2026-12-28 03:18 UTC

- Ledger: intact (head `dba4dc563723ad43`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2606 signals, 12960 outcomes, 279 live trades (4 new live signals this cycle, 2602 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1735 trades, win rate 50.2% (95% range 47.8%-52.5%, break-even 54.6%), expectancy -0.081/trade, net -140.4 units, profit factor 0.836, max drawdown 150.57 units
- Status FAILING; deterioration WATCH

