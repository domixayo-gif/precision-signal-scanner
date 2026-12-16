# Strategy E — RETIRED (was: tournament z-score reversion)

Strategy E is no longer part of the live scanner, the Telegram interface or any workflow. Tournament mode, tournament
displays and tournament prompts were removed; nothing in the bot registers for a tournament or spends money.

Why it was retired: on the bot's own journal (261 decided signals, 2026-12-16, broker candles, shadow outcomes at 5 minutes) it won
about 50%, against a break-even of about 54.6% at an 83% payout (see `AUDIT_2026-12.md`). Earlier holdout testing already rated it
"weak, unvalidated". There is currently no validated replacement; see the audit for what data is missing.

`zscore_strategy.py` is kept as research code only (used by `backtest.py` and the `learning/` research family). It is not
imported by `scanner.py`.
