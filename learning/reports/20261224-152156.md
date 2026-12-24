# Learning report 2026-12-24 15:21 UTC

- Ledger: intact (head `42cc468b7b0b9d35`)
- Safety invariants held: $1 fixed stake, $10 daily loss limit, $10 profit stop, 50-trade cap, no martingale, no real money.
- Memory: 1238 signals, 6122 outcomes, 105 live trades (55 new live signals this cycle, 1183 restored from the mirror)
- Baseline: `Z-b4aa2d527c` (genesis_unvalidated)

## What changed

Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.

## Data

No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.

## Live signal record (Strategy E, 5-minute shadow outcomes)

- 364 trades, win rate 52.2% (95% range 47.1%-57.4%, break-even 54.6%), expectancy -0.043/trade, net -15.8 units, profit factor 0.908, max drawdown 28.94 units
- Status UNPROVEN; deterioration HEALTHY

