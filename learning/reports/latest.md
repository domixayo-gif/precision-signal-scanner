# Learning report 2026-12-28 21:34 UTC

- Ledger: intact (head `5bc2d966738754af`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2671 signals, 13283 outcomes, 292 live trades (23 new live signals this cycle, 2648 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1800 trades, win rate 50.4% (95% range 48.1%-52.7%, break-even 54.6%), expectancy -0.076/trade, net -137.7 units, profit factor 0.844, max drawdown 158.27 units
- Status FAILING; deterioration HEALTHY

