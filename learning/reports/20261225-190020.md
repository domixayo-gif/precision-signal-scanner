# Learning report 2026-12-25 19:00 UTC

- Ledger: intact (head `ef7ad3e2b06d95c2`)
- Safety invariants held: fixed $1.00 stake, -$20.00 batch stop, +$30.00 batch target, 100-trade cap, PRACTICE only, no martingale.
- Memory: 2060 signals, 10231 outcomes, 279 live trades (228 new live signals this cycle, 1832 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 2-minute shadow outcomes)

- 1189 trades, win rate 49.5% (95% range 46.7%-52.4%, break-even 54.6%), expectancy -0.092/trade, net -109.9 units, profit factor 0.815, max drawdown 120.8 units
- Status FAILING; deterioration DETERIORATING

