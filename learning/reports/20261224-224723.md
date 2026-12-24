# Learning report 2026-12-24 22:47 UTC

- Ledger: intact (head `87923d090d4371df`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 1434 signals, 7102 outcomes, 251 live trades (62 new live signals this cycle, 1372 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 563 trades, win rate 48.1% (95% range 44.0%-52.3%, break-even 54.6%), expectancy -0.117/trade, net -66.0 units, profit factor 0.769, max drawdown 76.25 units
- Status FAILING; deterioration DETERIORATING

