# Precision Signal Scanner — full redesign roadmap

This roadmap is the source-of-truth checklist for the redesign. A phase is not complete merely because code exists: it needs tests, review, and evidence appropriate to that phase.

## Non-negotiable safety envelope

- PRACTICE account only; no real-money mode or credentials are to be enabled by this redesign.
- Fixed $1 stake.
- Stop a batch at -$20 confirmed net P/L.
- Stop a batch at +$30 confirmed net P/L.
- Maximum 100 accepted trades per batch.
- No martingale, grid, recovery staking, stake multiplication, or loss chasing.
- Do not change the owner's AUTO preference or start/stop the running scanner as part of research work.
- Runtime deployment is a separate step and requires explicit approval.

## Phase checklist

### Phase 0 — baseline audit
- [x] Inspect repository tree, workflows, strategy modules, batch manager, risk controls, journal, and learning package.
- [x] Verify the current safety constants in source.
- [x] Inspect open PRs and their CI state.
- [x] Inspect persisted bot-state snapshot and identify its timestamp/staleness.
- [x] Identify the separation between the candle/shadow learning engine and actual broker-executed trades.
- [ ] Complete a line-by-line review of every runtime and workflow module.
- [x] Record the GitHub Actions runtime inventory: no active main scanner run was found; the latest watchdog dispatch failed its test step. Any separate local/VPS process remains unverified from GitHub.

### Phase 1 — broker-confirmed evidence integrity
- [x] Add a pure evidence builder that treats closed batch archives as authoritative for settled broker results and realised net P/L.
- [x] Join broker trades to journal context by journal ID without discarding unmatched broker trades.
- [x] Detect duplicate order IDs, missing journal links, mismatched order IDs, journal-result disagreements, and shadow-result disagreements.
- [x] Calculate actual performance from recorded broker net P/L rather than assuming a fixed payout.
- [x] Add focused unit tests and wire them into validation and learning workflows.
- [x] Correct stale safety-limit text in generated learning reports and documentation.
- [ ] Obtain a green CI run for the final PR head, review the diff, and merge only with owner approval.

### Phase 2 — complete and durable data capture
- [x] Ensure every accepted broker order has a non-empty, durable journal ID before execution.
- [x] Persist pending journal rows as well as completed shadow rows, so a restart cannot lose the signal-to-order link.
- [x] Rebuild pending order mappings after restart.\n- [x] Restore today's and yesterday's remote journal shards synchronously before AUTO can place orders.\n- [x] Reconcile restored pending order mappings against the active batch before AUTO can start; repair missing journal links/results from batch truth, reject conflicting IDs/results, restore every active-batch signal day, and persist repairs before marking the journal ready.
- [x] Serialize scanner journal snapshot-and-write operations and publish detached snapshots to prevent stale local writes from overwriting newer rows.\n- [ ] Verify scanner and learning-workflow branch writes under simultaneous cross-process contention.
- [ ] Reconcile every settled batch trade to exactly one broker order and one signal record where available.
- [x] Report missing and mismatched journal/order links separately; preserve the broker result as authoritative.\n- [ ] Quarantine conflicting records for manual investigation; never silently treat missing data as a loss or a win.
- [x] Add data-quality gates and visible coverage percentages to reports.
- [ ] Add tests for delayed settlement, duplicate writes, partial journal publication, and end-to-end missing-journal recovery (restart, pending rows, forced IDs, synchronous remote restore, concurrent publication and fail-closed order tests are now present).
- [x] Final PR #41 validation passed: 300 tests, including scanner compilation and the full regression suite.
- [ ] Review PR #41 diff with the owner and obtain approval before merge/deployment.

### Phase 3 — strategy-specific historical replay
- [x] Confirm that backtest.py already replays B, M, E and F through the production signal functions.\n- [x] Add regression tests for replay timing, closed-candle boundaries, expiry pricing and exposure constraints.\n- [x] Integrate production B/M/E/F replay into each learning-cycle report (research-only; it cannot promote or change a live strategy).\n- [ ] Design independent promotion gates for production-strategy candidates; do not reuse Z-family registry results.
- [ ] Use closed candles only and reproduce live signal timing, entry delay, expiry timestamp, payout and execution constraints.
- [ ] Test replay outputs against recorded scanner signals and broker timestamps.
- [ ] Separate regular and OTC instruments and report their results independently.
- [ ] Store immutable market-data snapshots with source, time range, asset, timeframe, and integrity hashes.
- [x] Reject source assets with lookahead-unsafe, missing 1-minute bars, duplicate timestamps, or invalid OHLC data before production replay.\n- [ ] Verify replay entry-price approximation and broker expiry settlement against timestamped broker fills before using replay as promotion evidence.

### Phase 4 — fair strategy research and competition
- [x] Compare strategies on the same instruments, overlapping dates, market types, and market regimes.
- [x] Keep chronological training, validation, and final holdout periods separate; purge trades crossing split boundaries.
- [ ] Extend multiple-testing correction to every attempted parameter variant across research cycles (production replay comparison now corrects across 48 tests with one market class or 96 with both REGULAR and OTC, including six payout scenarios).
- [x] Report win rate, expectancy, profit factor, drawdown, trade count, active/no-trade day coverage, confidence intervals, and adjusted holdout p-values.
- [x] Stress-test historical holdout results across 70%, 75%, 80%, 83%, 85%, and 90% payout assumptions; these remain assumptions until observed broker payout history is captured.
- [x] Include no-trade days, rejected signal reasons, missing-data skips, and boundary-purged observations.
- [x] Do not rank or promote strategies from this comparison; small samples remain visibly unproven.
- [ ] Keep strategy versions immutable and reproducible.

### Phase 5 — evidence gates and learning
- [x] Use shadow results only for research leads and replay checks; promotion/rollback use linked broker-confirmed closed-batch results.
- [x] Require out-of-sample evidence before a candidate can enter forward testing.
- [x] Require at least 50 broker-confirmed PRACTICE forward trades over at least 2 days before promotion.
- [x] Check that blocked groups actually lose and that the candidate improves realised net P/L, not just win rate.
- [x] Apply sequential multiple-hypothesis correction and day-block bootstrap confidence intervals to repeated forward and monitoring tests.
- [x] Keep a candidate in monitoring until evidence is sufficient; no automatic promotion on weak samples.
- [x] Automatically roll back a promoted filter only when broker-confirmed results show statistically clear deterioration.
- [x] Keep learning changes block-only until broader strategy-parameter changes are independently validated.
- [ ] Obtain green CI on the final Phase 5 head and review before owner approval.

### Phase 6 — strategy eligibility and selection
- [x] Make strategy status explicit: research-only, forward-testing, eligible, suspended, or retired.
- [x] Never let an unproven strategy become eligible merely because it has the highest win rate; require 200 linked settled trades, 10 active days, net expectancy, PF, Wilson, drawdown and stability gates.
- [x] Compare broker results statistically with the $0 no-trade baseline and compare alternatives with the incumbent on common trading days.
- [x] Require stable results across at least 3 instruments, 2 UTC sessions, and 2 market regimes with minimum group samples.
- [x] Keep eligibility advisory only; do not change the currently selected strategy or AUTO state.
- [ ] Obtain green CI on the final Phase 6 head and review before owner approval.

### Phase 7 — execution and reliability audit
- [x] Verify PRACTICE account mode before every order and again before broker-result lookup; reconnect path re-verifies before trading resumes.
- [x] Prevent blind order resubmission after a timeout; reserve the request and reconcile against broker history. Unknown acceptance retains the asset reservation through expiry grace.
- [x] Reconcile accepted, rejected, unknown, open, and settled orders; unresolved results are marked unverified rather than guessed.
- [x] Enforce one-order-per-asset and three-open-trade constraints, including unresolved acceptance.
- [x] Add same-file compare-and-swap fencing to batch state and journal shards; preserve retries for unrelated branch movement and fail closed on stale writes.
- [x] Make daily-risk persistence an order-ID-deduplicated event ledger; merge concurrent order events with compare-and-swap and fail closed when an enabled daily limit cannot read/save shared state.
- [x] Add regression coverage for batch closure, archive durability, learning dispatch, completion marker, overlay load, and next-batch gate.
- [ ] Verify real cross-process GitHub branch contention with two independent writers; current tests simulate same-file version conflicts and 409 retries.
- [ ] Test runner cancellation, scheduled restart, and recovery without duplicate pollers or orders.
- [x] Apply the owner's approximately one-minute crash-restart target while documenting the platform limit: the scanner supervisor now caps process-exit backoff at 60 seconds. A dead/hung GitHub runner is still only checked by the five-minute watchdog schedule, and the stale-run test remains 20 minutes without a heartbeat plus 25 minutes of run age; GitHub Actions therefore cannot guarantee a restart within one minute after runner loss or a hang.
- [ ] Obtain green CI on final Phase 7 head and review before owner approval.

### Phase 8 — reporting and observability
- [x] Provide one authoritative learning-cycle report with scanner status timestamp and explicit fresh/stale/unavailable label.
- [x] Show actual broker-confirmed results separately from shadow and historical replay results.
- [x] Show strategy, asset, regular/OTC market, direction, UTC hour, regime, expiry, realised net per stake, and actual net P/L breakdowns.
- [x] Show aggregate last-scan rejection reasons, bounded per-asset accepted/rejected decisions for the most recent scan, and historical replay signal-rejection diagnostics.
- [x] Persist deduplicated per-asset decision history in versioned daily journal shards, restore/merge it across restarts, and include recent decisions and rejection reasons in learning reports.
- [x] Show data-quality failures, journal link coverage, mismatches, missing net values, duplicate IDs, last-known open/unknown orders, and learning status with freshness warnings.
- [x] Preserve the hash-chained audit trail for candidate tests, forward tests, promotion, monitoring and rollback.
- [ ] Obtain green CI on the final Phase 8 head and review before owner approval.

### Phase 9 — demo validation and deployment
- [ ] Run the complete unit and integration test suites.
- [ ] Run a no-order dry run and verify all safety invariants.
- [ ] Run controlled PRACTICE forward validation with fixed risk settings.
- [ ] Independently verify broker-confirmed results and batch/learning transitions.
- [ ] Publish a deployment checklist and rollback plan.
- [ ] Obtain explicit owner approval before merging runtime changes or restarting/deploying the scanner.
- [ ] Do not enable real-money mode as part of this project.

## Known baseline findings (December 18, 2026)

- The last persisted bot-state status snapshot inspected was timestamped December 17, 2026 20:09 UTC; it is stale and is not proof of the current running process.
- That saved Batch 1 snapshot showed 54 accepted trades, 52 settled, 2 unresolved/open, net -$2.67, and no archived batch yet.
- Within those 52 settled trades: Strategy E had 43 trades (23 wins, 20 losses, -$0.91 recorded net); Strategy M had 9 trades (4 wins, 5 losses, -$1.76 recorded net).
- In the saved journal shards, 35 of 43 Strategy E trades had a matching journal row; 33 of those 35 matched the shadow outcome at the traded expiry and 2 disagreed. Eight trades lacked a resolvable journal link in the inspected shards.
- Those are historical saved-snapshot findings only, not current live status and not a profitability claim.
- The learning workflow has no archived batch to review in that snapshot. The latest learning report is a separate scheduled shadow/research report and must not be mistaken for a completed broker-batch review.\n- The existing backtest.py replays production B/M/E/F entry functions. The Z-score family is separate research, not Strategy E; its descriptions and the live Strategy E shadow-expiry filter have been corrected. Production replay now appears in learning-cycle reports, with regular and OTC assets separated and invalid data excluded. It remains historical replay, not broker-confirmed proof.
- PR #39's test-only fix has green checks on its latest head but remains open and unmerged.
- PR #40 contains Phase 1 broker-evidence work; latest tested commit passed CI, but merge remains owner-controlled.\n- PR #41 contains Phase 2 journal durability; latest tested commit passed 300 tests, but merge remains owner-controlled.\n- PR #42 is Phase 3 production replay and must pass its own CI before review.

## Completion rule

Every unchecked item remains outstanding. If a phase is blocked by missing broker data, permissions, CI, or an owner decision, record the blocker and do not mark the phase complete.
