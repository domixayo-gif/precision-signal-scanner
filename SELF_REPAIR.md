# Learning is REPORT-ONLY (owner decision, 2026-12-29)

This file replaces the earlier "daily self-repair" policy. The owner withdrew every permission for the learning system to
apply what it learns.

## What the learning system does
- Studies completed demo trades and signals: why they won or lost (asset, direction, UTC hour, market regime, expiry).
- Tests ideas on later, unseen data and records the result, including a **recommendation** when an idea passes every test.
- Reports to the owner (daily review at 07:41 Paris; in-repo cycle every ~6 hours; `learning/` reports on `bot-state`).

## What it can never do
- Change the strategy, thresholds, filters, expiry, settings, workflows, AUTO mode, account or stake.
- Switch on a learned filter: `AUTO_PROMOTE = False` in `learning/strategy_review.py`. A validated candidate is recorded as
  `recommended` (not applied), no `overlay.json` is written, and the scanner keeps the strategy's own rules.
- Open, merge or deploy anything. The daily review uses read-only commands.

## Applying a recommendation
Only the owner decides. If they want a recommendation applied, they say so and a normal reviewed code change is made then
(tests, PR, merge only with no open trades). The batch limits ($1 stake, -$20 loss, +$30 profit, 100 trades, PRACTICE-only,
no martingale) are never part of any learning change.
