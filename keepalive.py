"""Keep the cloud scanner alive without relying on GitHub's schedules, which really run only every few hours.

Layers, all of which only START a replacement scanner run -- they never place an order, touch a limit or change a setting:
  1. HANDOFF   at ~5h30 of a 5h50 run the scanner asks GitHub for its replacement (waits for a quiet moment, hard stop at 5h45).
  2. STALL     if the main loop or a scan makes no progress for 3 minutes, the scanner asks for a replacement (which cancels the
               stuck run). With the start-up time of the new run the bot is back in under 5 minutes.
  3. NO BROKER after 15 minutes without a broker connection a replacement starts on a fresh machine.
  4. CHAIN     the workflow's "keep-running" job runs after the scanner job ends for ANY reason (crash, clean exit, failed set-up,
               lost machine) and starts the next run. A run cancelled on purpose (a newer run, or the owner pressing Cancel) is
               NOT restarted. Starts that keep failing are retried with growing pauses, and the owner is told on Telegram.
The replacement run resumes the persisted batch and the saved AUTO choice.
"""
import json as _json
import logging
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import requests
except ImportError:            # the keep-running job uses the machine's own Python, so a pip problem can never stop it
    requests = None

HANDOFF_AFTER_S = 330 * 60     # start handing over once the run is this old and no order request is in flight
HANDOFF_HARD_S = 345 * 60      # hand over regardless (the workflow ends the scanner step at 347 minutes, and layer 4 takes over)
STALL_AFTER_S = 3 * 60         # no progress for this long = stuck (longest normal pause between scans in 104 hours of logs: 53 s)
NO_BROKER_AFTER_S = 15 * 60    # no broker connection for this long = try from a fresh machine
MIN_REDISPATCH_S = 120         # do not spam GitHub; retry a failed request after this long
EARLY_FAILURE_S = 10 * 60      # a run that fails this soon never really started
RETRY_BASE_S, RETRY_MAX_S = 30, 600
DISPATCH_ATTEMPTS = 20         # about 18 minutes of asking before giving up (GitHub's own schedule is the last resort)
WORKFLOW = "scanner.yml"
API = "https://api.github.com"
ACTIVE_STATES = {"queued", "pending", "in_progress", "waiting", "requested"}


class _Reply:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return _json.loads(self._body or b"{}")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _plain_http(method):
    """The small part of `requests` used here, with the standard library only."""
    def call(url, headers=None, params=None, json=None, timeout=15):
        data = None if json is None else _json.dumps(json).encode()
        request = urllib.request.Request(url + ("?" + urllib.parse.urlencode(params) if params else ""), data=data, method=method,
                                         headers={**({"Content-Type": "application/json"} if data else {}), **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return _Reply(response.status, response.read())
        except urllib.error.HTTPError as error:
            return _Reply(error.code, error.read())
    return call


HTTP_GET = requests.get if requests else _plain_http("GET")
HTTP_POST = requests.post if requests else _plain_http("POST")


def decide(uptime_s, since_progress_s, orders_in_flight, since_last_dispatch_s=None, since_broker_ok_s=0):
    """Return 'stalled', 'no broker connection', 'handoff' or None. Pure function."""
    if since_last_dispatch_s is not None and since_last_dispatch_s < MIN_REDISPATCH_S:
        return None
    if since_progress_s >= STALL_AFTER_S:
        return "stalled"
    if since_broker_ok_s >= NO_BROKER_AFTER_S:
        return "no broker connection"
    if uptime_s >= HANDOFF_HARD_S:
        return "handoff"
    if uptime_s >= HANDOFF_AFTER_S and not orders_in_flight:
        return "handoff"
    return None


def _headers(token):
    return {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"}


def dispatch_next_run(repo, token, ref, post=None, failed_starts=0):
    """Ask GitHub to start a new scanner run. Never raises; never logs the token. Returns True when accepted."""
    if not (repo and token and ref):
        return False
    body = {"ref": ref}
    if failed_starts:
        body["inputs"] = {"failed_starts": str(failed_starts)}      # the next run knows how often starting failed before it
    try:
        response = (post or HTTP_POST)(f"{API}/repos/{repo}/actions/workflows/{WORKFLOW}/dispatches", headers=_headers(token),
                                       json=body, timeout=15)
        return response.status_code in (200, 201, 202, 204)
    except Exception as exc:                                  # network trouble must never crash the scanner
        logging.warning("KEEPALIVE: could not request a replacement scanner run: %s", type(exc).__name__)
        return False


def other_active_runs(repo, token, ref, current_run_id, get=None):
    """IDs of scanner runs (other than this one) that are queued or running. None = could not tell."""
    try:
        response = (get or HTTP_GET)(f"{API}/repos/{repo}/actions/workflows/{WORKFLOW}/runs", headers=_headers(token),
                                     params={"branch": ref, "per_page": 30}, timeout=15)
        response.raise_for_status()
        runs = response.json().get("workflow_runs", [])
        return [r["id"] for r in runs if r.get("status") in ACTIVE_STATES and str(r.get("id")) != str(current_run_id)]
    except Exception as exc:
        logging.warning("KEEPALIVE: could not list scanner runs: %s", type(exc).__name__)
        return None


def failed_starts(env, now):
    """How many starts in a row failed, this run included. 0 = the scanner had been working, so this is a normal restart."""
    def number(name, default):
        try:
            return float(env.get(name) or default)
        except ValueError:
            return default
    if now - number("SCANNER_STARTED_AT", now) >= EARLY_FAILURE_S:
        return 0
    return max(0, int(number("FAILED_STARTS", 0))) + 1


def tell_owner(env, text, post=None):
    """Best-effort Telegram message. Never raises and never logs the token."""
    token, chat = env.get("TELEGRAM_TOKEN", ""), env.get("TELEGRAM_CHAT_ID", "")
    if not (token and chat):
        return False
    try:
        return (post or HTTP_POST)(f"https://api.telegram.org/bot{token}/sendMessage", json={"chat_id": chat, "text": text},
                                   timeout=15).status_code == 200
    except Exception as exc:
        logging.warning("KEEPALIVE: could not send the Telegram message: %s", type(exc).__name__)
        return False


def chain_next(env=None, get=None, post=None, sleep=time.sleep, now=time.time):
    """Last job of the workflow: start the next run unless one is already active. Returns a short status string."""
    env = os.environ if env is None else env
    repo, token = env.get("GITHUB_REPOSITORY", ""), env.get("GITHUB_TOKEN", "")
    ref, run_id = env.get("GITHUB_REF_NAME", "") or "main", env.get("GITHUB_RUN_ID", "")
    if not (repo and token):
        return "skipped: no GitHub credentials in this environment"
    failures = failed_starts(env, now())
    if failures:                                   # set-up or tests failed, or the scanner died at once: try again, with growing pauses
        wait = min(RETRY_BASE_S * 2 ** min(failures - 1, 10), RETRY_MAX_S)
        print(f"KEEPALIVE: {failures} failed start(s) in a row; trying again in {wait} s", flush=True)
        if failures == 2 or failures % 10 == 0:
            tell_owner(env, f"⚠️ The bot could not start {failures} times in a row, so it is not trading right now. It keeps trying by itself.", post=post)
        sleep(wait)
    others = other_active_runs(repo, token, ref, run_id, get=get)
    if others:
        return f"skipped: another scanner run is already active ({others[0]})"
    # others is [] (nothing active) or None (unknown: starting one is safer than leaving the bot down; the new run
    # cancels any stray instance through the workflow concurrency group)
    for attempt in range(DISPATCH_ATTEMPTS):
        if dispatch_next_run(repo, token, ref, post=post, failed_starts=failures if attempt < 2 else 0):
            return "dispatched a new scanner run"
        sleep(min(15 * (attempt + 1), 60))
    return "FAILED to dispatch a new scanner run"


if __name__ == "__main__":
    outcome = chain_next() if (sys.argv[1:] or ["chain-next"])[0] == "chain-next" else "unknown command"
    print("KEEPALIVE chain-next:", outcome)
    raise SystemExit(1 if outcome.startswith(("FAILED", "unknown")) else 0)
