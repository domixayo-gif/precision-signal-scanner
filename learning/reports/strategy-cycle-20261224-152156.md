# Strategy learning cycle 20261224-152156 UTC

Batches reviewed this cycle: 1

## Strategy E — current version: original

- **Batch 1** (trade_cap): 90 E trades analysed, 46 wins / 44 losses, actual P/L $-5.79. Verdict: no_change.
  - no proposed change passed the strict out-of-sample gates; the strategy is unchanged
- All E trades studied so far: 90 settled, win rate 0.5111, expectancy -0.0647.
- Weakness seen: direction put lost 25 of 44 (not yet statistically clear).
- Weakness seen: regime slow|mixed lost 17 of 31 (not yet statistically clear).
- Weakness seen: hour 15 lost 8 of 13 (not yet statistically clear).
- Proposed: block blocked_hours_utc = 12 (training signals with blocked_hours_utc=12 won too rarely to break even (n=40, expectancy -0.422 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: min_oos_trades, oos_expectancy_gain, bootstrap_p, consistent_folds, blocked_group_really_loses, out-of-sample gain 0.0.
- Proposed: block blocked_hours_utc = 13 (training signals with blocked_hours_utc=13 won too rarely to break even (n=24, expectancy -0.390 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: min_oos_trades, oos_expectancy_gain, bootstrap_p, consistent_folds, blocked_group_really_loses, out-of-sample gain 0.0.
- Applied so far: 0; rolled back so far: 0.
- **Next learning action:** Study the next closed batch; the strategy stays on its current version.

## Strategy M — current version: original

- **Batch 1** (trade_cap): 9 M trades analysed, 4 wins / 5 losses, actual P/L $-1.76. Verdict: no_change.
  - no proposed change passed the strict out-of-sample gates; the strategy is unchanged
- All M trades studied so far: 9 settled, win rate 0.4444, expectancy -0.1867.
- Weakness seen: direction put lost 4 of 7 (not yet statistically clear).
- Weakness seen: hour 13 lost 2 of 3 (not yet statistically clear).
- Weakness seen: hour 19 lost 3 of 6 (not yet statistically clear).
- Proposed: block blocked_regimes = normal|choppy (training signals with blocked_regimes=normal|choppy won too rarely to break even (n=132, expectancy -0.196 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: blocked_group_really_loses, out-of-sample gain 0.0221.
- Proposed: block blocked_assets = USDINR-OTC (training signals with blocked_assets=USDINR-OTC won too rarely to break even (n=22, expectancy -0.501 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: oos_expectancy_gain, bootstrap_p, consistent_folds, blocked_group_really_loses, out-of-sample gain -0.0139.
- Proposed: block blocked_hours_utc = 3 (training signals with blocked_hours_utc=3 won too rarely to break even (n=40, expectancy -0.451 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: oos_expectancy_gain, bootstrap_p, consistent_folds, blocked_group_really_loses, out-of-sample gain 0.0.
- Proposed: block blocked_hours_utc = 6 (training signals with blocked_hours_utc=6 won too rarely to break even (n=40, expectancy -0.405 per $1)). Historical (out-of-sample) test: REJECTED, failed gates: oos_expectancy_gain, bootstrap_p, consistent_folds, blocked_group_really_loses, out-of-sample gain 0.0.
- Applied so far: 0; rolled back so far: 0.
- **Next learning action:** Study the next closed batch; the strategy stays on its current version.

Learning can only BLOCK signals. It cannot change the $1 stake, $20 loss limit, $30 profit target, 100-trade cap, PRACTICE-only rule, expiry or entry conditions.
Ledger head: 42cc468b7b0b9d355505499a91a357e08b65900f048444707b6477d25b043370
