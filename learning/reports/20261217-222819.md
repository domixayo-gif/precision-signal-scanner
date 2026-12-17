# Learning report 2026-12-17 22:28 UTC

- Ledger: intact (head `d3fb23e95ab999cc`)
- Safety invariants held: $1 fixed stake, $10 daily loss limit, $10 profit stop, 50-trade cap, no martingale, no real money.
- Memory: 1183 signals, 5847 outcomes, 61 live trades (206 new live signals this cycle, 977 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 5-minute shadow outcomes)

- 309 trades, win rate 52.6% (95% range 47.0%-58.2%, break-even 54.6%), expectancy -0.036/trade, net -11.2 units, profit factor 0.922, max drawdown 28.94 units
- Status UNPROVEN; deterioration HEALTHY

