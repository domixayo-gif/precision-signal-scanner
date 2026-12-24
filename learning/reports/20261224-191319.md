# Learning report 2026-12-24 19:13 UTC

- Ledger: intact (head `0e7e8f7cea9e14f1`)
- Safety invariants held: $1 fixed stake, $10 daily loss limit, $10 profit stop, 50-trade cap, no martingale, no real money.
- Memory: 1372 signals, 6792 outcomes, 206 live trades (134 new live signals this cycle, 1238 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 5-minute shadow outcomes)

- 498 trades, win rate 49.2% (95% range 44.8%-53.6%, break-even 54.6%), expectancy -0.098/trade, net -48.8 units, profit factor 0.803, max drawdown 55.83 units
- Status FAILING; deterioration DETERIORATING

