"""Tiny JSON-file store on a GitHub branch (used for state that must survive runner restarts).

Never logs the token. Network errors are raised to the caller, which decides what is safe.
"""
import base64
import json
import random
import threading
import time

import requests

# GitHub's contents API answers 409 when the branch moves while a write is in flight, so ANY other commit to the
# bot-state branch (status heartbeat, journal, batch archive, a learning push) can collide with ANY write, not just
# writes to the same file. Within this process all writes are serialised by one lock; across processes a conflict
# is retried with a fresh sha and jittered back-off. A write that still fails raises, and callers fail closed.
_WRITE_LOCK = threading.Lock()
SAVE_ATTEMPTS = 6
BACKOFF_BASE = 0.4


class GitHubFileStore:
    """retry_seconds > 0: a timeout, a dropped connection or a temporary GitHub error (429/5xx) is tried again for that long."""

    def __init__(self, token, repo, branch, path, timeout=8, http=requests, sleep=time.sleep, retry_seconds=0, clock=time.monotonic):
        self.token, self.repo, self.branch, self.path = token, repo, branch, path
        self.timeout, self.http, self.sleep = timeout, http, sleep
        self.retry_seconds, self.clock = float(retry_seconds), clock
        self.url = f"https://api.github.com/repos/{repo}/contents/{path}"
        self.headers = {"Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {token}",
                        "X-GitHub-Api-Version": "2022-11-28"}

    def _call(self, method, **kwargs):
        """One request, repeated while the trouble looks temporary. Repeating a write is safe: it always sends the same content."""
        started, wait = self.clock(), 1.0
        while True:
            try:
                response, error = getattr(self.http, method)(self.url, headers=self.headers, timeout=self.timeout, **kwargs), None
            except requests.RequestException as exc:
                response, error = None, exc
            temporary = error is not None or response.status_code == 429 or response.status_code >= 500
            if not temporary or self.clock() - started + wait > self.retry_seconds:
                if error is not None:
                    raise error
                return response
            self.sleep(wait)
            wait = min(wait * 2, 8.0)

    def _get(self):
        return self._call("get", params={"ref": self.branch})

    def load(self):
        """Return the stored dict, or None when the file does not exist yet. Raises on any other error."""
        response = self._get()
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return json.loads(base64.b64decode(response.json().get("content", "")).decode() or "{}")

    def save(self, data):
        body = base64.b64encode((json.dumps(data, separators=(",", ":")) + "\n").encode()).decode()
        last = None
        with _WRITE_LOCK:
            for attempt in range(SAVE_ATTEMPTS):
                current = self._get()
                payload = {"message": f"bot state: {self.path}", "content": body, "branch": self.branch}
                if current.status_code == 200:
                    payload["sha"] = current.json().get("sha")
                elif current.status_code != 404:
                    current.raise_for_status()
                response = self._call("put", json=payload)
                if response.status_code in (409, 422) and attempt < SAVE_ATTEMPTS - 1:
                    last = response
                    self.sleep(BACKOFF_BASE * (2 ** attempt) * (0.5 + random.random()))
                    continue
                response.raise_for_status()
                return True
        if last is not None:
            last.raise_for_status()
        return False
