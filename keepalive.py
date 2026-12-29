"""Keep the cloud scanner alive without relying on GitHub's (often delayed) scheduled watchdog.

Layers, all of which only START a replacement scanner run -- they never place an order, touch a limit or change a setting:
  1. HANDOFF   at ~5h30 of a 5h50 run the scanner asks GitHub for its replacement (waits for a quiet moment, hard stop at 5h45).
  2. STALL     if the main loop makes no progress for 10 minutes, the scanner asks for a replacement (which cancels the stuck run).
  3. CHAIN     when the scanner process ends by itself (crash / clean exit), a final workflow step starts the next run unless
               another run is already active. A run cancelled on purpose (the owner pressing Cancel) is NOT restarted.
The replacement run resumes the persisted batch; orders nobody can track are counted as unverified losses (batch_manager).
"""
import logging
import os
import sys

import requests

HANDOFF_AFTER_S = 330 * 60     # start handing over once the run is this old and no order request is in flight
HANDOFF_HARD_S = 345 * 60      # hand over regardless (GitHub kills the job at 350 minutes)
STALL_AFTER_S = 10 * 60        # main loop silent this long = stuck
MIN_REDISPATCH_S = 120         # do not spam GitHub; retry a failed request after this long
WORKFLOW = "scanner.yml"
API = "https://api.github.com"
ACTIVE_STATES = {"queued", "pending", "in_progress", "waiting", "requested"}


def decide(uptime_s, since_progress_s, orders_in_flight, since_last_dispatch_s=None):
    """Return 'stalled', 'handoff' or None. Pure function."""
    if since_last_dispatch_s is not None and since_last_dispatch_s < MIN_REDISPATCH_S:
        return None
    if since_progress_s >= STALL_AFTER_S:
        return "stalled"
    if uptime_s >= HANDOFF_HARD_S:
        return "handoff"
    if uptime_s >= HANDOFF_AFTER_S and not orders_in_flight:
        return "handoff"
    return None


def _headers(token):
    return {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"}


def dispatch_next_run(repo, token, ref, post=requests.post):
    """Ask GitHub to start a new scanner run. Never raises; never logs the token. Returns True when accepted."""
    if not (repo and token and ref):
        return False
    try:
        response = post(f"{API}/repos/{repo}/actions/workflows/{WORKFLOW}/dispatches", headers=_headers(token),
                        json={"ref": ref}, timeout=15)
        return response.status_code in (200, 201, 202, 204)
    except Exception as exc:                                  # network trouble must never crash the scanner
        logging.warning("KEEPALIVE: could not request a replacement scanner run: %s", type(exc).__name__)
        return False


def other_active_runs(repo, token, ref, current_run_id, get=requests.get):
    """IDs of scanner runs (other than this one) that are queued or running. None = could not tell."""
    try:
        response = get(f"{API}/repos/{repo}/actions/workflows/{WORKFLOW}/runs", headers=_headers(token),
                       params={"branch": ref, "per_page": 30}, timeout=15)
        response.raise_for_status()
        return [r["id"] for r in response.json().get("workflow_runs", [])
                if r.get("status") in ACTIVE_STATES and str(r.get("id")) != str(current_run_id)]
    except Exception as exc:
        logging.warning("KEEPALIVE: could not list scanner runs: %s", type(exc).__name__)
        return None


def chain_next(env=None, get=requests.get, post=requests.post):
    """Final workflow step: start the next run unless one is already active. Returns a short status string."""
    env = os.environ if env is None else env
    repo, token = env.get("GITHUB_REPOSITORY", ""), env.get("GITHUB_TOKEN", "")
    ref, run_id = env.get("GITHUB_REF_NAME", "") or "main", env.get("GITHUB_RUN_ID", "")
    if not (repo and token):
        return "skipped: no GitHub credentials in this environment"
    others = other_active_runs(repo, token, ref, run_id, get=get)
    if others:
        return f"skipped: another scanner run is already active ({others[0]})"
    # others is [] (nothing active) or None (unknown: starting one is safer than leaving the bot down; the new run
    # cancels any stray instance through the workflow concurrency group)
    return "dispatched a new scanner run" if dispatch_next_run(repo, token, ref, post=post) else "FAILED to dispatch a new scanner run"


if __name__ == "__main__":
    print("KEEPALIVE chain-next:", chain_next() if (sys.argv[1:] or ["chain-next"])[0] == "chain-next" else "unknown command")
