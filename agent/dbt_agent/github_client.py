"""Minimal GitHub REST client (issues, comments, PRs) plus session markers.

The token is a short-lived GitHub App installation token minted by the
workflow (actions/create-github-app-token), so PRs come from the bot account
and a human can approve them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from .github_app import TokenProvider

MARKER_RE = re.compile(r"<!--\s*dbt-agent:session=(sesn_[A-Za-z0-9_]+)(?:\s+issue=(\d+))?\s*-->")


def marker(session_id: str, issue: int) -> str:
    return f"<!-- dbt-agent:session={session_id} issue={issue} -->"


def find_marker(texts: list[str]) -> tuple[str, int | None] | None:
    """Return (session_id, issue) from the LAST marker found in the given texts."""
    found = None
    for text in texts:
        for match in MARKER_RE.finditer(text or ""):
            found = (match.group(1), int(match.group(2)) if match.group(2) else None)
    return found


@dataclass
class GitHub:
    tokens: TokenProvider
    repository: str  # owner/repo

    def __post_init__(self) -> None:
        self._http = httpx.Client(
            base_url=f"https://api.github.com/repos/{self.repository}",
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
            timeout=30,
        )

    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.tokens.token()}"}
        resp = self._http.request(method, path, headers=headers, **kw)
        resp.raise_for_status()
        return resp

    # ---- issues & comments -------------------------------------------------
    def get_issue(self, number: int) -> dict:
        return self._req("GET", f"/issues/{number}").json()

    def comments(self, number: int) -> list[dict]:
        out, page = [], 1
        while True:
            batch = self._req("GET", f"/issues/{number}/comments", params={"per_page": 100, "page": page}).json()
            out += batch
            if len(batch) < 100:
                return out
            page += 1

    def comment(self, number: int, body: str) -> dict:
        return self._req("POST", f"/issues/{number}/comments", json={"body": body}).json()

    def create_issue(self, title: str, body: str, labels: list[str] | None = None) -> dict:
        return self._req("POST", "/issues", json={"title": title, "body": body, "labels": labels or []}).json()

    def add_labels(self, number: int, labels: list[str]) -> None:
        if labels:
            self._req("POST", f"/issues/{number}/labels", json={"labels": labels})

    def open_issues(self, label: str) -> list[dict]:
        items = self._req("GET", "/issues", params={"state": "open", "labels": label, "per_page": 100}).json()
        return [i for i in items if "pull_request" not in i]

    def thread_session(self, number: int) -> tuple[str, int | None] | None:
        """Session marker from an issue/PR body and its comments (latest wins)."""
        issue = self.get_issue(number)
        texts = [issue.get("body") or ""] + [c.get("body") or "" for c in self.comments(number)]
        return find_marker(texts)

    # ---- pull requests -------------------------------------------------------
    def find_open_pr(self, branch: str) -> dict | None:
        owner = self.repository.split("/")[0]
        prs = self._req("GET", "/pulls", params={"state": "open", "head": f"{owner}:{branch}"}).json()
        return prs[0] if prs else None

    def upsert_pr(self, branch: str, title: str, body: str, labels: list[str]) -> dict:
        existing = self.find_open_pr(branch)
        if existing:
            pr = self._req("PATCH", f"/pulls/{existing['number']}", json={"title": title, "body": body}).json()
        else:
            pr = self._req("POST", "/pulls", json={"title": title, "head": branch, "base": "main", "body": body}).json()
        self.add_labels(pr["number"], labels)
        return pr
