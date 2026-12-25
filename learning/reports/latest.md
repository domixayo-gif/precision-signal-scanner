# Learning report 2026-12-25 12:36 UTC

- Ledger: intact (head `97b780c4a53b20bb`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 1832 signals, 9091 outcomes, 278 live trades (155 new live signals this cycle, 1677 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 961 trades, win rate 49.7% (95% range 46.6%-52.9%, break-even 54.6%), expectancy -0.088/trade, net -85.1 units, profit factor 0.821, max drawdown 108.75 units
- Status FAILING; deterioration HEALTHY

