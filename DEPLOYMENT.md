# Running the scanner 24/7

**Status: configured, NOT yet deployed or verified.** Nothing below has been run against a real host.

## Safety defaults
- DEMO (PRACTICE) order execution is ON by default once AUTO is started. `ORDER_EXECUTION=off` turns
  all order placement off. Real-money trading is possible only when the owner authorizes it (see `LIVE_TRADING.md`); the default is PRACTICE and the account mode is verified before every order.
- Every order uses the same fixed stake (`STAKE` in `scanner.py`). There is no martingale, grid or recovery staking.
- An order request that gets no answer within 12 s is NOT forgotten: the pair stays reserved, a late reply is
  tracked, and otherwise the broker history is checked after expiry. If nothing matches it is reported as
  "ORDER UNKNOWN" and excluded from P/L (never guessed).
- Safety stops (daily loss limit $20, +$30 daily profit stop, 200-trade daily cap (all persisted per UTC day and latched: a restart cannot reset them), repeated timeouts, account-mode or balance problems) switch AUTO OFF and the OFF state is saved. AUTO is never resumed automatically afterwards; only your START AUTO restarts it. Only a temporary connection drop resumes by itself.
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
Already runs without your devices, but it is the weakest option: runs are capped at 350 minutes
(it restarts every 6 h), schedules can be delayed, and GitHub disables scheduled workflows after
60 days of repo inactivity. Use A or B for dependable 24/7.

## Monitoring
Logs: console/`docker logs`, plus `LOG_DIR/scanner.log` (5 MB x 3 rotation). Secrets are redacted.
Telegram heartbeat every 5 minutes. Lines to watch: `BROKER RECONNECT FAILED`, `THREAD CRASHED`,
`MAIN LOOP ERROR`, `SUPERVISOR: scanner exited`.
