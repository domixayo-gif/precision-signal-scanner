# Learning report 2026-12-17 13:45 UTC

- Ledger: intact (head `02f02d9285f4545c`)
- Safety invariants held: $1 fixed stake, $10 daily loss limit, $10 profit stop, 50-trade cap, no martingale, no real money.
- Memory: 977 signals, 4826 outcomes, 23 live trades (160 new live signals this cycle, 817 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 5-minute shadow outcomes)

- 266 trades, win rate 50.2% (95% range 44.2%-56.2%, break-even 54.6%), expectancy -0.080/trade, net -21.3 units, profit factor 0.836, max drawdown 28.94 units
- Status FAILING; deterioration DETERIORATING

