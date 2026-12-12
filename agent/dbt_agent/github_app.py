"""Mint (and refresh) GitHub App installation tokens.

Installation tokens live one hour, and an agent session can run longer, so the
orchestrator mints its own and rotates them on the session's repo resource.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime

import httpx
import jwt


class TokenProvider:
    def __init__(self, repository: str, app_id: str = "", private_key: str = "", static_token: str = ""):
        self.repository = repository
        self.app_id = app_id
        self.private_key = private_key
        self._token = static_token
        self._expires = float("inf") if static_token and not app_id else 0.0
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, repository: str) -> "TokenProvider":
        return cls(
            repository,
            app_id=os.environ.get("APP_ID", ""),
            private_key=os.environ.get("APP_PRIVATE_KEY", ""),
            static_token=os.environ.get("GITHUB_TOKEN", ""),
        )

    @property
    def is_app(self) -> bool:
        return bool(self.app_id and self.private_key)

    def token(self) -> str:
        with self._lock:
            if self.is_app and time.time() > self._expires - 600:  # refresh 10 min early
                self._token, self._expires = self._mint()
            if not self._token:
                raise RuntimeError("No GitHub credentials: set APP_ID/APP_PRIVATE_KEY or GITHUB_TOKEN.")
            return self._token

    def _mint(self) -> tuple[str, float]:
        now = int(time.time())
        app_jwt = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": self.app_id}, self.private_key, "RS256")
        headers = {"Authorization": f"Bearer {app_jwt}", "Accept": "application/vnd.github+json"}
        with httpx.Client(base_url="https://api.github.com", headers=headers, timeout=30) as http:
            inst = http.get(f"/repos/{self.repository}/installation")
            inst.raise_for_status()
            tok = http.post(f"/app/installations/{inst.json()['id']}/access_tokens")
            tok.raise_for_status()
            body = tok.json()
        expires = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00")).timestamp()
        return body["token"], expires
