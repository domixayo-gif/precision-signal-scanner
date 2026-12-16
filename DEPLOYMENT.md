# Running the scanner 24/7

**Status: configured, NOT yet deployed or verified.** Nothing below has been run against a real host.

## Safety defaults
- `ORDER_EXECUTION` unset = the scanner scans and sends Telegram alerts only. No orders, even if
  `auto_mode.json` says AUTO is ON. Set `ORDER_EXECUTION=demo` only if you deliberately want PRACTICE orders.
- Live (real-money) trading is not supported by this configuration; the code verifies PRACTICE mode.
- A broker connection does **not** imply order permission; only `ORDER_EXECUTION=demo` + START AUTO does.
- The existing EMA $1→$2→$4 martingale is unchanged and is reachable only when execution is enabled.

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
