# Redesign release gate — do not skip

This document is the final hand-off checklist. A green unit-test suite is necessary, not sufficient, for a trading deployment.

## Hard safety envelope

- PRACTICE (DEMO) only.
- Fixed $1 stake.
- Batch stop at -$20.
- Batch target +$30.
- Maximum 100 accepted trades per batch.
- No martingale, grid, recovery staking, or loss chasing.
- No automatic strategy switch.
- No merge/deployment or scanner restart without explicit owner approval.
- Never treat a stale status snapshot as proof that the scanner is running.

## Merge order

1. PR #39 — test-only alignment for the learning-gated batch progression tests. Its CI passed, but it is unmerged. Merging to main can trigger the scanner workflow.
2. PR #40 — broker-confirmed trade evidence.
3. PR #41 — durable signal journal and order traceability.
4. PR #42 — production replay and evidence separation.
5. PR #43 — fair common-window strategy comparison.
6. PR #45 — broker-confirmed forward promotion and rollback gates. PR #44 is obsolete and closed.
7. PR #46 — broker-confirmed strategy eligibility.
8. PR #47 — shared-state fencing and journal write integrity.
9. PR #48 — broker observability and freshness-labelled status.

Do not merge a stacked PR before its base PR. Re-check the head SHA and CI on each PR immediately before merging.

## Pre-deployment checks

- All required validation and scanner tests are green on the exact merge commit.
- scanner.yml can pass its Check scanner step. If it fails, the scanner launch step is skipped.
- Confirm PRACTICE mode from the broker, not from a saved setting.
- Confirm the active strategy, AUTO preference, fixed stake, batch limits, open/unknown orders, journal restore and batch-to-journal reconciliation, and batch-state persistence from a fresh status heartbeat.
- Confirm there is only one active scanner workflow run.
- Run the no-order safety tests before allowing any broker order.
- Do not fetch candle history using a second IQ Option login while the scanner is running; use an offline export or a separately authorised research session.
- Do not promote any strategy or filter until its historical and broker-forward gates pass.

## Evidence required before strategy eligibility

- Broker-confirmed settled results with unique order IDs and verified journal links.
- Exact realised net P/L, not inferred win/loss labels.
- At least 200 trades over at least 10 active days for strategy eligibility.
- Stability across at least 3 assets, 2 UTC sessions, and 2 regimes.
- Positive net expectancy against the $0 no-trade baseline with statistical confidence.
- A same-day comparison against the active incumbent for an alternative strategy.
- A separate owner decision before any strategy change.

## Known external blockers (must be refreshed before deployment)

- The saved bot-state heartbeat and batch snapshot previously inspected were stale; they do not prove current runtime health.
- The bot-state branch had no batches archive directory when inspected, so closed-batch broker learning could not be verified from archived data.
- Historical candle data was absent from the saved research report; the optional history download was disabled to avoid a second broker login.
- Historical replay does not contain observed per-trade broker payout. The default is an 83% assumption; the fair comparison now stress-tests 70–90% scenarios, but actual payout history must be captured before promotion.
- The recorded Strategy E shadow sample was below break-even and negative in expectancy; it is not proof of a profitable edge.
- The daily loss tracker is configured with limit 0 (disabled). The -$20 batch loss stop is active in code, but a separate daily cap is not. Do not invent a daily cap; confirm the intended value before enabling one.
- The scanner workflow now runs under `supervisor.py`, which restarts a crashed scanner child with exponential backoff capped at 60 seconds. This only covers a child-process exit while the GitHub runner remains alive. A dead/hung runner is still checked by a five-minute watchdog schedule and classified stale only after a 20-minute-old heartbeat plus a 25-minute-old run, so a one-minute restart cannot be guaranteed after runner loss or a hang.
- The watchdog ran at 2026-12-18 07:16 UTC and dispatched the scanner at 07:17 UTC, but the scanner workflow failed its test step on three batch/learning-gate tests, so its scanner-start step was skipped. No active main scanner run was found at the latest inspection. PR #39 contains test-only corrections and has green CI, but remains unmerged.
- The latest scanner status available at inspection was timestamped 2026-12-17 20:09 UTC. Refresh before treating any account, AUTO, batch, or open-order field as current.

## Final acceptance

The project is not complete for live operation until:
1. all PRs are merged in order with green checks,
2. the scanner is confirmed running with a fresh PRACTICE heartbeat,
3. a closed PRACTICE batch is archived and reconciled to broker/journal evidence,
4. learning consumes that archive and saves its report/overlay before the next batch,
5. broker-forward validation has enough data to evaluate the candidate,
6. a separate owner decision authorizes any deployment or strategy change.

Passing tests does not guarantee profitability.
