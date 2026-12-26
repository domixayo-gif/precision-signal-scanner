# Learning report 2026-12-26 10:36 UTC

- Ledger: intact (head `6ffde272dde180eb`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2543 signals, 12645 outcomes, 279 live trades (238 new live signals this cycle, 2305 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1672 trades, win rate 50.4% (95% range 48.0%-52.9%, break-even 54.6%), expectancy -0.076/trade, net -126.8 units, profit factor 0.845, max drawdown 146.6 units
- Status FAILING; deterioration HEALTHY

