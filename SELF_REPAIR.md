# Daily self-repair policy for Strategy E (owner-authorized, PRACTICE/DEMO only)

The owner asked for a learning system that studies yesterday's losses every morning, corrects the strategy when the evidence
supports it, redeploys, and keeps doing so. This file is the contract the daily review (scheduled task "Daily Strategy E
learning review") follows. Nothing here may weaken `batch_manager.py` or `learning/safety.py`.

## What it may change (Strategy E only)
- Add or remove **block-only** conditions in `scanner.py`/`strategy_overlay` terms: skip UTC hours, assets, market regimes or a
  direction. It may never create a trade the original rules would not have taken.
- **Tighten** an existing E threshold (RSI 30/70, band width) within one step. It may never loosen one to get more trades.
- It may **revert** a previous self-repair change when forward results are worse.

## What it may never change
$1 stake, -$20 batch loss, +$30 batch profit, 100-trade cap, PRACTICE-only, no martingale/grid/recovery staking, safety stops,
account selection, AUTO state, other strategies (B, M, F), secrets handling.

## Evidence required before ANY change (otherwise change nothing and say so)
1. Only Bollinger-era E data (signals after 2026-12-26 13:45:41 UTC, orders with expiry >= 10 min). Never the retired EMA data.
2. Chronological split: fit on the older ~65%, confirm on the newer ~35%. No lookahead.
3. Out-of-sample: at least 60 trades/signals kept, the blocked group must lose significantly, gain >= 0.02 per trade, same sign in
   at least 2 of 3 time folds, and the multiple-testing count of every variant tried that day is reported and corrected for.
4. Full test suite passes; GitHub checks pass.
5. A one-line, plain-language reason ("slow, choppy market at 22:00 UTC lost 24 of 36") is recorded in the PR and in `learning/`.

## Deploying
- Open a PR from `claude/learning-YYYY-MM-DD`, wait for checks, then merge ONLY IF the batch has **0 open trades** and the account
  is PRACTICE. Merging restarts the scanner; the open batch resumes unchanged.
- Do not enable AUTO. After the merge, start the scanner (`scanner.yml` dispatch) **only if `auto_mode.json` already says
  `auto_enabled: true`** (the owner's own choice). A safety stop is never overridden.
- The next morning, compare the forward results of the change with the unchanged rules; if worse, revert it the same way.

## Honesty
Most days the correct outcome is "not enough evidence, nothing changed". A demo account makes no real money; the review must say so.
