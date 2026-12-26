# Strategy E: Bollinger + RSI reversion — UNPROVEN TEST (practice account only)

**Rule.** On a just-closed 5-minute candle of a regular (non-OTC) FX pair:
CALL when close < lower Bollinger(20, 2) band and RSI(14) < 30; PUT when close > upper band and RSI(14) > 70.
The order asks IQ Option for about 15 minutes, which its expiry table turns into 10, 15 or 20 minutes (binary type). Fixed $1 stake, existing batch limits (-$20 / +$30 / 100 trades), PRACTICE only (unchanged code guards). AUTO is still started only by the owner's START AUTO.

**Why this and not the old E.** The old EMA pullback E has 129 wins / 157 losses (45%) in batches 1-4 and 50.4% over 1,672 shadow signals; break-even is 54.6% at an 83% payout.

**Evidence (45 days of IQ Option 1-minute candles, 8 regular pairs, ties refunded, 83% payout, IQ's real expiry rules, 15 s entry delay).**
Chosen from 310 combinations, so the result is biased upward. First 65% of the period: 58% wins, +5.7% per trade (about 1,490 trades). Last 35%: 57% wins, +5.7% (about 830 trades).
Warning signs: by actual expiry, 10/15/25-minute cases were +5% to +11% but the exactly-20-minute cases were about 0%, which a real edge should not do, and 45 days is short.
OTC pairs showed no edge at all and are excluded. Honest expected result: somewhere between about -3% and +3% per trade; it could be zero or negative.

**Pass/fail, fixed before the test.**
- Count only settled PRACTICE trades of this strategy, from the first trade after this change.
- At 150 trades: win rate (wins / (wins + losses)) below 50% => stop, FAIL, retire this rule.
- At 300 trades: PASS only if win rate >= 54.6% AND net >= $0. Otherwise FAIL.
- PASS means "not disproven". It is not proof; about 1,000 trades are needed before any real-money decision.
Log each trade's real expiry and payout (the bot logs "Expiry request" and the broker payout) so the 83% assumption can be checked.

**Known limits.** The broker may reject 10-20 minute binary orders on some pairs (untested here; rejected orders cost nothing). Only signals scanned within 90 s of the 5-minute close are traded. At most 3 trades are open at once, so 15-minute trades throttle the rate.
