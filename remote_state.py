"""Tiny JSON-file store on a GitHub branch (used for state that must survive runner restarts).

Never logs the token. Network errors are raised to the caller, which decides what is safe.
"""
import base64
import json

import requests


class GitHubFileStore:
    def __init__(self, token, repo, branch, path, timeout=8, http=requests):
        self.token, self.repo, self.branch, self.path = token, repo, branch, path
        self.timeout, self.http = timeout, http
        self.url = f"https://api.github.com/repos/{repo}/contents/{path}"
        self.headers = {"Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {token}",
                        "X-GitHub-Api-Version": "2022-11-28"}

    def _get(self):
        return self.http.get(self.url, headers=self.headers, params={"ref": self.branch}, timeout=self.timeout)

    def load(self):
        """Return the stored dict, or None when the file does not exist yet. Raises on any other error."""
        response = self._get()
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return json.loads(base64.b64decode(response.json().get("content", "")).decode() or "{}")

    def save(self, data):
        body = base64.b64encode((json.dumps(data, separators=(",", ":")) + "\n").encode()).decode()
        for attempt in range(2):
            current = self._get()
            payload = {"message": f"bot state: {self.path}", "content": body, "branch": self.branch}
            if current.status_code == 200:
                payload["sha"] = current.json().get("sha")
            elif current.status_code != 404:
                current.raise_for_status()
            response = self.http.put(self.url, headers=self.headers, json=payload, timeout=self.timeout)
            if response.status_code == 409 and attempt == 0:
                continue
            response.raise_for_status()
            return True
        return False
