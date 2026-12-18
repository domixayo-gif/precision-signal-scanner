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

These PRs are stacked. Merge the top of the stack into its parent branch first, then work downward, so the final merge of PR #40 into `main` contains every phase. Merging #40 into `main` before its dependent PRs would leave later work on side branches.

1. PR #39 — retarget its base to `redesign/phase-1-broker-evidence`, then merge its test-only alignment into that Phase 1 branch. This keeps the test-only change inside the stack and avoids triggering the main scanner workflow before final integration.
2. PR #48 — merge into the Phase 7 branch used as its base.
3. PR #47 — after its head branch contains #48, merge into the Phase 6 branch.
4. PR #46 — after its head branch contains #47/#48, merge into the Phase 5 branch.
5. PR #45 — merge into the Phase 4 branch.
6. PR #43 — merge into the Phase 3 branch.
7. PR #42 — merge into the Phase 2 branch.
8. PR #41 — merge into the Phase 1 branch.
9. PR #40 — final merge into `main`; this brings Phase 1–8 plus PR #39's tests onto the default branch and may trigger the scanner workflow.

After each stacked merge, refresh the next parent PR's head SHA and require green CI on that exact updated head before merging it. Use a merge commit (not squash) to preserve the stack ancestry. Never merge a child PR into `main` directly while its base is a phase branch.

## Pre-deployment checks

- All required validation and scanner tests are green on the exact merge commit.
- scanner.yml can pass its Check scanner step. If it fails, the scanner launch step is skipped.
- Confirm PRACTICE mode from the broker, not from a saved setting.
- Confirm the active strategy, AUTO preference, fixed stake, batch limits, open/unknown orders, journal restore and batch-to-journal reconciliation, and batch-state persistence from a fresh status heartbeat.
- Confirm there is only one active scanner workflow run.
- Run the no-order safety tests before allowing any broker order.
- Do not fetch candle history using a second IQ Option login while the scanner is running; use an offline export or a separately authorised research session.
- Do not promote any strategy or filter until its historical and broker-forward gates pass.

## Deployment checklist and rollback plan

### Deployment checklist (owner-operated only)
1. Review the exact PR head SHAs and require green scanner + validation checks for every phase in merge order.
2. Merge one phase at a time; wait for its workflow checks before merging the next dependent phase.
3. Before any scanner workflow restart, confirm the broker session is PRACTICE and verify the current strategy, AUTO preference, $1 stake, -$20 / +$30 batch stops, 100-trade cap, and open/unknown orders from a fresh heartbeat.
4. Confirm journal restore and active-batch reconciliation succeeded; if either is unavailable, leave AUTO off. Settled trades with complete broker order IDs and realised net P/L but missing journal context are quarantined and excluded from learning/promotion; any open or unsettled trade missing its journal link still blocks AUTO.
5. The first integrated scanner workflow is deliberately launched with `ORDER_EXECUTION=off`; verify a fresh broker-confirmed PRACTICE heartbeat, journal restore/reconciliation, batch state, and owner STOP controls with no orders. Only after those checks pass, remove the temporary workflow override in a separately reviewed change, let the scanner restart, and verify controlled $1 PRACTICE orders and settled results against broker history.
6. Confirm one scanner workflow is active, the supervisor is managing the child process, the watchdog is healthy, and the owner can issue STOP AUTO or cancel the workflow.
7. Do not enable REAL mode, increase stake, change batch limits, or promote a strategy as part of this release.

### Rollback plan
1. If order state, journal links, batch P/L, account mode, or learning status disagrees with broker evidence, immediately issue Telegram `STOP AUTO`. If Telegram is unavailable, cancel the active scanner workflow from GitHub Actions; do not start a replacement until the old run is confirmed stopped.
2. Do not retry an order with unknown broker acceptance. Keep its reservation and reconcile it against broker order history; unresolved results remain unverified.
3. Preserve the `bot-state` branch, batch archives, journal shards, learning reports, and workflow logs. Never reset or delete persistent state to make a restart appear healthy.
4. Revert runtime PRs in reverse dependency order (#48, #47, #46, #45, #43, #42, #41, #40, then #39 only if required). Revert the exact merge commits; do not force-push or rewrite the persistent state branch.
5. Run the scanner compile and no-order tests on the rollback commit. Confirm PRACTICE mode and fresh batch/journal reconciliation before allowing any new order.
6. Keep AUTO off until the owner has reviewed the incident and explicitly approves resuming PRACTICE operation.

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
- The saved active-batch snapshot also contained 9 settled trades without journal IDs; all 9 had broker order IDs, $1 stake, expiry and realised net P/L. Phase 8 now quarantines these settled records from learning/promotion while allowing safe reconciliation; any open/unsettled record missing its journal link or any incomplete/conflicting broker evidence still blocks AUTO.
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
