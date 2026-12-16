# Real-money trading (owner-controlled)

The scanner supports both DEMO (PRACTICE) and REAL accounts. **It always starts on PRACTICE.**
Nothing in this repository switches to real money by itself; only the owner can, in these steps.

## What the owner must do to enable REAL
1. In the environment (`.env` / secrets), set ALL of:
   - `ACCOUNT_MODE=REAL`
   - `LIVE_TRADING_CONFIRM=I-AUTHORIZE-REAL-MONEY-TRADING`
   - `ORDER_STAKE=<fixed stake per trade>` (set explicitly; never changed by results)
   - `LIVE_MAX_STAKE=<hard cap>` (`ORDER_STAKE` must not exceed it)
   - `DAILY_LOSS_LIMIT=<amount>` (UTC day; open stakes and unknown results count as losses)
2. Restart the scanner. If any item is missing or wrong it **stays on PRACTICE** and logs why
   (`ACCOUNT CONFIG:` lines at startup).
3. Send `START AUTO` in Telegram. It replies with a one-time code; send `CONFIRM LIVE <code>`
   within 2 minutes. Only then can real orders be placed.

## Safeguards that stay on in REAL mode
- Broker account mode is verified as exactly `REAL` before every order (and results lookup);
  a mismatch blocks the order and stops AUTO.
- REAL AUTO is never resumed after a restart or saved to the repo; each run needs a fresh `CONFIRM LIVE`.
- Fixed stake, no martingale/grid/recovery staking. Daily loss limit persists in `STATE_DIR/daily_pnl.json`
  (use a persistent volume; GitHub Actions runners lose it, so use a VPS/Docker for REAL).
- `STOP AUTO` works at any time. `ORDER_EXECUTION=off` disables all orders.

## To return to demo
Unset `ACCOUNT_MODE` (or set `PRACTICE`) and restart.

No strategy here has a verified edge (no backtest exists). Real money can be lost.
