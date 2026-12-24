# Strategy learning cycle 20261224-191319 UTC

Batches reviewed this cycle: 2

## Strategy E — current version: original

- **Batch 2** (trade_cap): 100 E trades analysed, 47 wins / 53 losses, actual P/L $-14.01. Verdict: no_change.
  - no proposed change passed the strict out-of-sample gates; the strategy is unchanged
- All E trades studied so far: 190 settled, win rate 0.4895, expectancy -0.1043.
- Weakness seen: direction put lost 52 of 93 (statistically clear).
- Weakness seen: hour 15 lost 18 of 28 (statistically clear).
- Weakness seen: regime slow|mixed lost 34 of 65 (not yet statistically clear).
- Proposed: block blocked_hours_utc = 12 (training signals with blocked_hours_utc=12 won too rarely to break even (n=40, expectancy -0.422 per $1)). Historical (out-of-sample) test: SKIPPED.
- Proposed: block blocked_hours_utc = 13 (training signals with blocked_hours_utc=13 won too rarely to break even (n=24, expectancy -0.390 per $1)). Historical (out-of-sample) test: SKIPPED.
- Applied so far: 0; rolled back so far: 0.
- **Next learning action:** Study the next closed batch; the strategy stays on its current version.

## Strategy M — current version: original

- All M trades studied so far: 9 settled, win rate 0.4444, expectancy -0.1867.
- Weakness seen: direction put lost 4 of 7 (not yet statistically clear).
- Weakness seen: hour 13 lost 2 of 3 (not yet statistically clear).
- Weakness seen: hour 19 lost 3 of 6 (not yet statistically clear).
- Applied so far: 0; rolled back so far: 0.
- **Next learning action:** Study the next closed batch; the strategy stays on its current version.

Learning can only BLOCK signals. It cannot change the $1 stake, $20 loss limit, $30 profit target, 100-trade cap, PRACTICE-only rule, expiry or entry conditions.
Ledger head: 0e7e8f7cea9e14f1715916e766f387ff4b8f225735b5310c983453bf1436b825
