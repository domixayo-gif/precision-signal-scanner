# Self-improving learning system

A research loop that measures the scanner's strategy, works out why it loses, proposes one-variable changes, tests them
out-of-sample, forward-tests the survivors, and only then records a *validated* version. It is plain Python (standard
library only), deterministic, and cannot trade.

```
python -m learning cycle            # one cycle (CI runs this every 6 hours)
python -m learning loop --hours 6   # continuous, for a VPS
python -m learning verify | history | show | restore --version Z-xxxx --reason "..."
```
State lives in `learning_state/` locally and on the `bot-state` branch under `learning/` in CI.

## The loop (maps to the video's four rules)

| Video rule | Here |
|---|---|
| Accurate | Candles come from the broker's own `get_candles` via `fetch_history.py`; signals use only closed candles; entry/expiry use `order_expiry.calculate_raw_expiry`, the live rule. Facts are immutable once stored. |
| Reliable | State is mirrored to git (`signals.jsonl`, `ledger.jsonl`); a fresh runner rebuilds its memory. A failed cycle never touches trading. |
| Well-defined goal | `criteria.py`: success = PROVEN (>=200 out-of-sample trades, expectancy >= +0.03/trade, profit factor >= 1.1, win-rate lower bound above break-even, drawdown <= 15 units). Failure = FAILING (win-rate upper bound below break-even, or expectancy <= -0.05). Thresholds are stored in the ledger. |
| Self-improving | `analysis.py` -> `hypotheses.py` -> `experiments.py` -> `registry.py`, scientific method, one variable at a time. |

Cycle order (`engine.py`): verify ledger and safety invariants -> restore memory -> ingest live journals -> forward-test pending candidates (at most one promotion per cycle) -> evaluate the baseline (by market condition, deterioration, luck check) -> analyse training-set losses -> generate hypotheses -> run controlled experiments -> write report and knowledge base.

## What counts as an improvement

1. **One variable.** The candidate differs from the incumbent baseline in exactly one parameter (a list filter by one element). Anything else is refused.
2. **Same data, same rules.** Both are replayed on identical candles with the live entry delay, broker expiry rule, <=3 open trades and one per asset.
3. **Chronological split.** First 60% = training (analysis only). The last 40% = out-of-sample, cut into 3 folds.
4. **Gates (all must pass).** >=60 OOS trades; retains >=40% of trades for restrictive filters; OOS expectancy gain >= 0.02/trade; day-block bootstrap p-value below 0.05 divided by (1 + experiments already run on this OOS window); positive in >=2 of 3 folds; drawdown within limit.
5. **Forward test.** A candidate that passes is only `backtest_validated`. It is promoted to baseline only after it beats the baseline by the margin on candles that arrived *after* validation (>=50 trades), without hitting the daily loss limit on more days in the session simulator.
6. Rejected candidates are kept forever with their numbers, so nothing is retried until the data has grown by 30%.

Streaks: `stats.luck_assessment` gives the exact binomial p-value against the break-even win rate, adjusted for the number of variants tried, and the exact chance of the observed win streak at break-even.

## Versions and history

`registry.py` derives all state from the hash-chained `ledger.jsonl` (every criteria change, version, pre-registered experiment, full gate results, status change and baseline change is a record linking to the previous one's SHA-256). Version snapshots are content-addressed (`Z-<hash>`) and written read-only. Statuses: `genesis_unvalidated`, `candidate`, `backtest_validated`, `promoted`, `rejected`, `superseded`, `retired`. `python -m learning restore --version <id>` returns to a previously promoted baseline by appending a new record.

`deploy.cleared_params(state_dir)` is what a consumer may read: parameters only for a `promoted` baseline and only while the ledger verifies; otherwise `None`. **The live scanner does not read it yet** (see Limits).

## Safety model

* `safety.validate_params` is a strict whitelist with ranges: signal logic only. `stake`, `martingale`, limits, caps, account or order parameters are rejected by name.
* `safety.verify_scanner_invariants` checks the real source: fixed `$1` stake, `-$20` batch loss limit, `+$30` batch target, `100` accepted trades per batch, PRACTICE-only execution and no stake multiplication. Daily P/L is informational, not a trading stop.
* `SessionSimulator` applies the same stops to every simulated session. No martingale anywhere.
* The package imports no broker client and no network library. A test enforces this.
* Real-money mode is never touched or enabled.

## Extension point for an LLM

Drop `[{"param": "lookback", "value": 20, "rationale": "..."}]` into `learning_state/proposals.json`. Proposals are validated by the same whitelist, forced into the one-variable form and judged by the same gates as built-in hypotheses. An LLM can be a better *source* of ideas; it cannot be the judge.

## Broker evidence and current limits\n\nThe per-batch review reads settled order outcomes and realised net P/L from closed batch archives. The batch record is authoritative. It joins journal context by journal ID and reports missing links, order-ID mismatches, journal-result mismatches, and disagreement between the broker result and the shadow outcome at the traded expiry. Missing journal context never deletes a broker-confirmed trade.\n\nImportant: candidate generation and its historical/out-of-sample comparison still use shadow candle outcomes. Broker-confirmed trades are currently used for executed-performance reporting and loss-concentration clues; a separate broker-confirmed forward-promotion gate is a remaining redesign step. A shadow result is not proof of an executed trade result.\n\n## Limits (read these)

* Backtest evidence is only as good as the candles. OTC prices are broker-synthetic; the 83% payout is an assumption. Candle download is untested against the live broker (same caveat as `fetch_history.py`).
* The OOS window is reused across cycles, which is why the alpha shrinks with each experiment, and why the forward test on new data is the real arbiter.
* With a 54.6% break-even, a genuinely profitable binary-options rule may simply not exist in the search space. The system will then keep reporting "no validated improvement"; that is the correct outcome, not a bug.
* Promotion records a validated version. Wiring `deploy.cleared_params` into `scanner.py` is a deliberate separate, owner-reviewed step.
