# Running the scanner 24/7

**Status: configured, NOT yet deployed or verified.** Nothing below has been run against a real host.

## Safety defaults
- DEMO (PRACTICE) order execution is ON by default once AUTO is started. `ORDER_EXECUTION=off` turns
  all order placement off. Real-money trading is possible only when the owner authorizes it (see `LIVE_TRADING.md`); the default is PRACTICE and the account mode is verified before every order.
- Every order uses the same fixed stake (`STAKE` in `scanner.py`). There is no martingale, grid or recovery staking.
- An order request that gets no answer within 12 s is NOT forgotten: the pair stays reserved, a late reply is
  tracked, and otherwise the broker history is checked after expiry. If nothing matches it is reported as
  "ORDER UNKNOWN" and excluded from P/L (never guessed).
- Trading runs in numbered **batches** (see BATCHES.md): fixed $1 stake, a batch ends at -$20, +$30 or 100 accepted trades, and the next batch starts automatically while AUTO stays on. A restart resumes the SAME batch.
- **AUTO goes OFF, and stays off until your START AUTO, only when:** you send STOP AUTO, you switch to a *different* strategy, the broker reports an account that is not PRACTICE, three order requests in a row get no answer, or the balance is too small for the stake. Each of these is saved, so a restart never undoes it.
- **Everything technical is a pause, not a stop.** While the broker does not answer, the demo account or the balance cannot be confirmed, or GitHub cannot read or save the trade record, no order is sent. The bot keeps trying and continues by itself with the same strategy, batch and AUTO setting. The same is true after a crash, a freeze (replaced after 3 minutes without progress) and the planned hand-over about every 5.5 hours.
- Telegram commands sent while the bot restarts are carried out when it is back (the last hour; a STOP AUTO always).
- AUTO state is also saved to `STATE_DIR/auto_mode.json`, so a VPS without a GitHub token keeps it across restarts.

## Environment variables
See `.env.example`. Required to scan: `IQ_EMAIL`, `IQ_PASSWORD`. Required for alerts/commands:
`TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` (without the chat ID all Telegram commands are ignored).
Dependencies: `requirements.txt` (Python 3.12; `iqoptionapi` pinned to a commit).

## Option A — any small VPS or home server with Docker (recommended)
1. Get a Linux VPS (any provider), install Docker.
2. `git clone` this repo, `cp .env.example .env`, fill it in (leave `ORDER_EXECUTION` empty at first).
3. `docker compose up -d --build`
4. Check: `docker compose logs -f scanner` — expect `SCANNER STARTING`, `BROKER CONNECTING`,
   `Connected in PRACTICE`, periodic `scan finished` lines. Then send STATUS in Telegram.
5. Crash test: `docker kill <container>` — it should come back within seconds (`restart: unless-stopped`).

## Option B — systemd without Docker
Use `scanner.service` (comments inside). `Restart=always` plus `supervisor.py` restarts crashes.

## Option C — existing GitHub Actions setup
Already runs without your devices, but it is the weakest option: one run can last at most 6 hours. The scanner therefore starts its
own replacement (about a minute of pause every 5.5 hours), and the `keep-running` job starts the next run after any crash or failed
start (see `keepalive.py`). GitHub itself can still be down or slow, and it disables scheduled workflows after 60 days of repo
inactivity. Use A or B for dependable 24/7.

## Monitoring
Logs: console/`docker logs`, plus `LOG_DIR/scanner.log` (5 MB x 3 rotation). Secrets are redacted.
Telegram heartbeat every 5 minutes. Lines to watch: `BROKER RECONNECT FAILED`, `THREAD CRASHED`,
`MAIN LOOP ERROR`, `SUPERVISOR: scanner exited`.

## Batches and learning (cloud)
See BATCHES.md. The scanner workflow needs `contents: write` and `actions: write` (already set) so it can save batch state and start the learning workflow. No extra secrets are needed. Only one scanner instance can own the batch state: an older runner is fenced automatically and cannot place orders.
