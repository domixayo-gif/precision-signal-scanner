# Strategy learning cycle 20261225-051301 UTC

Batches reviewed this cycle: 1, 2, 3

## Strategy E — current version: original

- **Batch 1** (trade_cap): 90 E trades analysed, 46 wins / 44 losses, actual P/L $-5.79. Verdict: no_change.
  - no proposed change passed the strict out-of-sample gates; the strategy is unchanged
- **Batch 2** (trade_cap): 100 E trades analysed, 47 wins / 53 losses, actual P/L $-14.01. Verdict: no_change.
  - no proposed change passed the strict out-of-sample gates; the strategy is unchanged
- **Batch 3** (loss_limit): 64 E trades analysed, 25 wins / 38 losses, actual P/L $-17.55. Verdict: no_change.
  - no proposed change passed the strict out-of-sample gates; the strategy is unchanged
- All E trades studied so far: 254 settled, win rate 0.4664, expectancy -0.1459.
- Weakness seen: direction put lost 73 of 130 (statistically clear).
- Weakness seen: hour 22 lost 24 of 36 (statistically clear).
- Weakness seen: regime slow|choppy lost 56 of 107 (not yet statistically clear).
- Proposed: block blocked_hours_utc = 12 (training signals with blocked_hours_utc=12 won too rarely to break even (n=40, expectancy -0.422 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: oos_expectancy_gain, bootstrap_p, consistent_folds, drawdown_ok, blocked_group_really_loses, out-of-sample gain 0.0.
- Proposed: block blocked_hours_utc = 13 (training signals with blocked_hours_utc=13 won too rarely to break even (n=24, expectancy -0.390 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: oos_expectancy_gain, bootstrap_p, consistent_folds, drawdown_ok, blocked_group_really_loses, out-of-sample gain 0.0.
- Proposed: block blocked_hours_utc = 12 (training signals with blocked_hours_utc=12 won too rarely to break even (n=40, expectancy -0.422 per $1)). Historical (out-of-sample) test: SKIPPED.
- Proposed: block blocked_hours_utc = 13 (training signals with blocked_hours_utc=13 won too rarely to break even (n=24, expectancy -0.390 per $1)). Historical (out-of-sample) test: SKIPPED.
- Proposed: block blocked_hours_utc = 12 (training signals with blocked_hours_utc=12 won too rarely to break even (n=40, expectancy -0.422 per $1)). Historical (out-of-sample) test: SKIPPED.
- Proposed: block blocked_hours_utc = 13 (training signals with blocked_hours_utc=13 won too rarely to break even (n=24, expectancy -0.390 per $1)). Historical (out-of-sample) test: SKIPPED.
- Applied so far: 0; rolled back so far: 0.
- **Next learning action:** Study the next closed batch; the strategy stays on its current version.

## Strategy M — current version: original

- **Batch 1** (trade_cap): 9 M trades analysed, 4 wins / 5 losses, actual P/L $-1.76. Verdict: no_change.
  - no proposed change passed the strict out-of-sample gates; the strategy is unchanged
- All M trades studied so far: 9 settled, win rate 0.4444, expectancy -0.1867.
- Weakness seen: direction put lost 4 of 7 (not yet statistically clear).
- Weakness seen: hour 13 lost 2 of 3 (not yet statistically clear).
- Weakness seen: hour 19 lost 3 of 6 (not yet statistically clear).
- Proposed: block blocked_assets = USDINR-OTC (training signals with blocked_assets=USDINR-OTC won too rarely to break even (n=22, expectancy -0.501 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: oos_expectancy_gain, bootstrap_p, consistent_folds, blocked_group_really_loses, out-of-sample gain -0.0139.
- Proposed: block blocked_hours_utc = 3 (training signals with blocked_hours_utc=3 won too rarely to break even (n=40, expectancy -0.451 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: oos_expectancy_gain, bootstrap_p, consistent_folds, blocked_group_really_loses, out-of-sample gain 0.0.
- Proposed: block blocked_hours_utc = 6 (training signals with blocked_hours_utc=6 won too rarely to break even (n=40, expectancy -0.405 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: oos_expectancy_gain, bootstrap_p, consistent_folds, blocked_group_really_loses, out-of-sample gain 0.0.
- Proposed: block blocked_hours_utc = 1 (training signals with blocked_hours_utc=1 won too rarely to break even (n=40, expectancy -0.359 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: oos_expectancy_gain, bootstrap_p, consistent_folds, blocked_group_really_loses, out-of-sample gain 0.0.
- Applied so far: 0; rolled back so far: 0.
- **Next learning action:** Study the next closed batch; the strategy stays on its current version.

Learning can only BLOCK signals. It cannot change the $1 stake, $20 loss limit, $30 profit target, 100-trade cap, PRACTICE-only rule, expiry or entry conditions.
Ledger head: e38a5ce6a14e51db8db7c692a37d4bbcaf97e69fd851dad6f2670536da3d6b7c
