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
_EXPECTED_SHA_UNSET = object()


class StateVersionConflict(RuntimeError):
    """The shared JSON file changed since the caller read it; stale state must not overwrite it."""



class GitHubFileStore:
    def __init__(self, token, repo, branch, path, timeout=8, http=requests, sleep=time.sleep):
        self.token, self.repo, self.branch, self.path = token, repo, branch, path
        self.timeout, self.http, self.sleep = timeout, http, sleep
        self.url = f"https://api.github.com/repos/{repo}/contents/{path}"
        self.headers = {"Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {token}",
                        "X-GitHub-Api-Version": "2022-11-28"}

    def _get(self):
        return self.http.get(self.url, headers=self.headers, params={"ref": self.branch}, timeout=self.timeout)

    def load_with_version(self):
        """Return (stored dict or None, file SHA or None) from one consistent read."""
        response = self._get()
        if response.status_code == 404:
            return None, None
        response.raise_for_status()
        body = response.json()
        return json.loads(base64.b64decode(body.get("content", "")).decode() or "{}"), body.get("sha")

    def load(self):
        """Return the stored dict, or None when the file does not exist yet. Raises on any other error."""
        return self.load_with_version()[0]

    def save(self, data, expected_sha=_EXPECTED_SHA_UNSET):
        body = base64.b64encode((json.dumps(data, separators=(",", ":")) + "\n").encode()).decode()
        last = None
        with _WRITE_LOCK:
            for attempt in range(SAVE_ATTEMPTS):
                current = self._get()
                payload = {"message": f"bot state: {self.path}", "content": body, "branch": self.branch}
                current_sha = current.json().get("sha") if current.status_code == 200 else None
                if current.status_code not in (200, 404):
                    current.raise_for_status()
                if expected_sha is not _EXPECTED_SHA_UNSET and current_sha != expected_sha:
                    raise StateVersionConflict("shared state file changed since it was read; refusing stale overwrite")
                if current.status_code == 200:
                    payload["sha"] = current_sha
                response = self.http.put(self.url, headers=self.headers, json=payload, timeout=self.timeout)
                if response.status_code in (409, 422) and attempt < SAVE_ATTEMPTS - 1:
                    last = response
                    self.sleep(BACKOFF_BASE * (2 ** attempt) * (0.5 + random.random()))
                    continue
                response.raise_for_status()
                return True
        if last is not None:
            last.raise_for_status()
        return False
