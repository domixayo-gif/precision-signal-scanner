# Trading batches and the learning loop

## The only trading limits (PRACTICE)
| Rule | Value | Where |
|---|---|---|
| Stake | fixed **$1**, never changed by any result | `batch_manager.BATCH_STAKE`, `scanner.py order_stake = STAKE` |
| Batch loss limit | **-$20** confirmed net (a further $1 stake that could break it is refused) | `batch_manager.BATCH_LOSS_LIMIT` |
| Batch profit target | **+$30** confirmed net | `batch_manager.BATCH_PROFIT_TARGET` |
| Batch trade cap | **100** accepted trades (requests with unknown acceptance count too) | `batch_manager.BATCH_MAX_TRADES` |
| Account | **PRACTICE only** (a REAL account is refused by the batch system) | `batch_manager.PRACTICE_ONLY` |
| Martingale / grid / recovery staking | none | stake is a constant |
| Daily loss limit | **removed** as a trading restriction (daily P/L is still recorded for information) | `scanner.py DAILY` has limit 0 |

These are constants in code, not environment variables. The learning system cannot change them (see below).

## Life of a batch
1. `START AUTO` (or a restart with AUTO wanted) resumes the **current** batch. A restart never creates a new batch or resets its count, P/L or history.
2. Before every order the scanner **reserves** it in the batch and saves the batch (local file + `bot-state` branch). If the state cannot be read or saved, no order is sent (fail closed); the scanner tries again every 30 seconds and continues the same batch once the complete record is saved. If another scanner instance owns it, this one never trades again. A reservation also counts against the cap and the loss room, so a lost reply can never leave an untracked trade.
3. Results are recorded from the broker. Unknown results/acceptances are counted as full losses.
4. When a limit is reached the batch is `closing`: no new orders, AUTO goes off **without** clearing the AUTO wish, and the scanner waits for open trades to settle (orders nobody can track become unverified losses after expiry + 3 min).
5. The batch is closed, archived to `bot-state/batches/batch-NNNN.json`, and the report is sent (batch number, accepted trades, wins/losses, P/L, stop reason, learning status).
6. If AUTO is still wanted and every safety check passes, **batch N+1 starts automatically** once the learning review is finished, or after an hour if the review is late (it is only a report and still follows). After a manual STOP AUTO or any safety stop it does not.

State files on `bot-state`: `batch_state.json` (live), `batches/batch-NNNN.json` (closed batches), `learning/` (ledger, reviews, overlay).

## Learning loop
When any batch closes, the scanner asks the `Learning cycle (research only)` workflow to review it (it also runs every 6 hours as a fallback):
1. Find the strategy that actually traded (B, M, E or F). Strategy E (EMA Precision Pullback) is reviewed from its own journal outcomes.
2. Analyse executed trades and the strategy's whole signal journal for loss concentrations (hour, asset, market regime, direction).
3. Propose one-element **block-only** filters from the training part of the journal.
4. Backtest each on later unseen data: >=60 kept trades, >=40% retention, gain >= 0.02/trade, day-block bootstrap, >=2 of 3 folds, drawdown, and an exact test that the **blocked** signals really lose.
5. A survivor is only `backtest_validated`. It is **promoted** only after >=50 forward trades over >=2 days on signals that arrived after validation also pass.
6. A promoted filter is written to `learning/overlay.json`; the scanner reads it (`strategy_overlay.py`) and may then **skip** matching signals. Nothing else.
If any step fails, the strategy keeps its existing rules. `python -m learning overlay-retire --strategy M --reason "..."` removes a promoted filter.

**What the learning loop can never change:** the stake, the -$20/+$30/100 limits, PRACTICE-only, the expiry, the strategy's entry rules, martingale rules (none exist). `learning/safety.py` checks these against the source on every run and aborts if they drifted; overlays that contain any other key are rejected by the scanner.

## Research-family distinction

The historical-candle `learning.engine` experiments use a separate Z-score mean-reversion family (Z). They are not Strategy E (EMA20/50 pullback). Only `review-batches` reviews the strategy that actually traded. The live E journal uses nested shadow outcomes (`{target_ts, result}`), which the reviewer must read; legacy flat outcome strings are also supported.

## Honest limits
- Evidence comes from the signal journal (capped at 40 signals per strategy per hour, not exposure-limited) on broker-synthetic OTC prices.
- On pure random data the backtest stage falsely validated 1 candidate in 40 runs; the forward test exists to catch those. A planted weak hour was found in 7 of 10 runs of a 10-day journal.
- With a break-even win rate near 54.6% a strategy may simply have no improvable weakness; the correct output is then "no change".

## The continuous learning loop (B, M, E, F)

Every closed batch (any stop reason) is reviewed once by `python -m learning review-batches` (the 6-hourly learning workflow; a loss-limit batch also dispatches it immediately).

1. **Study** – settled trades of each strategy that traded (E included) and its journal signals; a permanent `lesson` record goes into the hash-chained ledger.
2. **Discover** – recurring loss concentrations (hour, asset, regime, direction) become block-only hypotheses.
3. **Test** – each hypothesis is backtested on later, unseen journal data (>=60 out-of-sample trades, bootstrap, folds, drawdown, "blocked group really loses").
4. **Forward test** – >=50 newer signals over >=2 days must confirm it.
5. **Apply** – only then is `learning/overlay.json` written; the scanner reads it and may only SKIP matching signals (feeds back into E's decisions).
6. **Monitor** – after promotion, signals with the filter are compared with signals without it. After 50 signals, if it is worse than the original rules (or below break-even), it is **rolled back automatically** and not re-promoted on the same data.
7. **Report** – each cycle writes `learning/strategy_report.md` (+ `learning/reports/strategy-cycle-*.md`): what each strategy did, weaknesses, proposals, test results, applied/rolled back, active version (`original` or `O-…`).

The loop can never change the $1 stake, $20/$30 limits, 100-trade cap, PRACTICE-only rule, expiry or entry conditions (`learning/safety.py` checks this against the source before every review).

## Learning trigger and persistence (updated)
- **Every closed batch** (loss limit, profit target, 100-trade cap, any other stop) is archived first; only then is the learning workflow requested, once per batch (`scanner.learning_housekeeping`). Failures are retried after 10 minutes, a review that never appears is requested again after 45 minutes, and the 6-hourly cycle remains the backup. The review only ever reads closed batches. A learning failure changes only the batch's `learning` status, never orders or P/L.
- **GitHub 409 Conflict:** the contents API returns 409 when the `bot-state` branch moves while a write is in flight, so any other commit (status heartbeat, journal, archive, a learning push) can collide with a batch save. All writes in the scanner are now serialised by one lock and retried up to 6 times with a fresh sha and jittered back-off. If it still fails, the save raises, `BATCH.error` is set and **no order can be placed** (fail closed). Instance fencing and the reserve-before-order rule are unchanged.
