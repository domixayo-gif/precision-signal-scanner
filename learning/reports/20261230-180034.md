# Learning report 2026-12-30 18:00 UTC

- Ledger: intact (head `1b6edb7dd3cfbf2c`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2787 signals, 14209 outcomes, 349 live trades (9 new live signals this cycle, 2778 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1916 trades, win rate 50.4% (95% range 48.1%-52.6%, break-even 54.6%), expectancy -0.077/trade, net -148.3 units, profit factor 0.842, max drawdown 167.11 units
- Status FAILING; deterioration HEALTHY

