"""CLI: python -m dbt_agent <mode>

  issue   --number N   new request / bootstrap (issue labeled `dbt-agent` or `new-dbt-project`)
  comment              resume a session from an `/agent ...` comment   (reads GITHUB_EVENT_PATH)
  review               resume from a "changes requested" PR review     (reads GITHUB_EVENT_PATH)
  watch                failed pipeline runs -> autofix; undeclared RAW tables -> onboarding
  health               weekly health review

Only users with write access to the repo can trigger the agent. On a public
repo anyone can open issues or comment, and every session costs money and reads
the triggering text as instructions.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date

import anthropic

from . import prompts, watch
from .config import Config, load
from .github_app import TokenProvider
from .github_client import GitHub
from .session import SessionRunner
from .snowflake_client import Snowflake
from .tools import ToolContext

log = logging.getLogger("dbt_agent")
TRUSTED_PERMISSIONS = {"admin", "maintain", "write"}


class App:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.gh = GitHub(TokenProvider.from_env(cfg.github_repository), cfg.github_repository)
        self.sf = Snowflake(cfg)
        self.client = anthropic.Anthropic()
        self.max_minutes = int(os.environ.get("AGENT_MAX_MINUTES", "120"))

    def is_trusted(self, login: str) -> bool:
        if not login or login.endswith("[bot]"):
            return False
        resp = self.gh._req("GET", f"/collaborators/{login}/permission").json()
        return resp.get("permission") in TRUSTED_PERMISSIONS

    def runner(self, thread: int) -> SessionRunner:
        return SessionRunner(self.client, self.cfg, ToolContext(self.cfg, self.sf, self.gh, thread), self.max_minutes)

    def start(self, thread: int, title: str, events: list[dict]) -> None:
        runner = self.runner(thread)
        runner.create(title, events)
        self._finish(runner, thread)

    def resume(self, thread: int, session_id: str, text: str) -> None:
        runner = self.runner(thread)
        runner.attach(session_id)
        try:
            runner.send_message(text)
        except anthropic.BadRequestError as exc:
            self.gh.comment(thread, f"dbt-agent could not resume the session: `{exc.message}`")
            return
        self._finish(runner, thread)

    def _finish(self, runner: SessionRunner, thread: int) -> None:
        try:
            runner.run_turn()
        finally:
            self.gh.comment(thread, runner.summary_comment())


def _event_payload() -> dict:
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        raise SystemExit("GITHUB_EVENT_PATH is not set (comment/review modes run inside GitHub Actions).")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def cmd_issue(app: App, number: int) -> None:
    issue = app.gh.get_issue(number)
    sender = _event_payload().get("sender", {}).get("login", "") if os.environ.get("GITHUB_EVENT_PATH") else ""
    if sender and not app.is_trusted(sender):
        log.warning("Ignoring #%s: %s lacks write access", number, sender)
        return
    if app.gh.thread_session(number):
        log.info("#%s already has an agent session; use /agent to continue it", number)
        return
    labels = {lbl["name"] for lbl in issue.get("labels", [])}
    if "new-dbt-project" in labels:
        events = prompts.bootstrap(issue)
    elif "dbt-agent" in labels:
        events = prompts.request(issue, app.cfg.default_project)
    else:
        log.info("#%s has no agent label; nothing to do", number)
        return
    app.start(number, f"#{number} {issue['title']}", events)


def cmd_comment(app: App) -> None:
    payload = _event_payload()
    body = (payload["comment"].get("body") or "").strip()
    author = payload["comment"]["user"]["login"]
    thread = payload["issue"]["number"]
    if not body.lower().startswith("/agent") or not app.is_trusted(author):
        return
    found = app.gh.thread_session(thread)
    if not found:
        app.gh.comment(thread, "No dbt-agent session is linked to this thread. Add the `dbt-agent` label to an issue to start one.")
        return
    session_id, _ = found
    app.resume(thread, session_id, prompts.resume(thread, author, body[len("/agent"):].strip()))


def cmd_review(app: App) -> None:
    payload = _event_payload()
    review, pr = payload["review"], payload["pull_request"]
    if review.get("state") != "changes_requested" or not app.is_trusted(review["user"]["login"]):
        return
    found = app.gh.thread_session(pr["number"])
    if not found:
        return
    text = prompts.resume(pr["number"], review["user"]["login"],
                          f"Changes requested on PR #{pr['number']}:\n\n{review.get('body') or ''}\n\n"
                          "Also read the PR's inline review comments with git/GitHub context if referenced. "
                          "Update the same branch and PR.")
    app.resume(pr["number"], found[0], text)


def cmd_watch(app: App) -> None:
    for group_id, rows in watch.new_failures(app.sf, app.gh, app.cfg):
        body = watch.failure_issue_body(group_id, rows)
        issue = app.gh.create_issue(f"Pipeline failure: {rows[0].get('NAME')} ({str(rows[0].get('SCHEDULED_TIME'))[:16]})",
                                    body, [watch.FAILURE_LABEL])
        app.start(issue["number"], f"autofix #{issue['number']}", prompts.autofix(issue, body, app.cfg.default_project))
    tables = watch.undeclared_raw_tables(app.sf, app.gh, app.cfg)
    if tables:
        listing = "\n".join(f"- `RAW.{t}`" for t in tables)
        issue = app.gh.create_issue(f"Onboard new source tables: {', '.join(tables)[:80]}",
                                    f"New tables in ANALYTICS.RAW with no dbt source:\n{listing}",
                                    [watch.ONBOARD_LABEL])
        app.start(issue["number"], f"onboard #{issue['number']}",
                  prompts.onboard(issue, [f"ANALYTICS.RAW.{t}" for t in tables], app.cfg.default_project))
    if not tables:
        log.info("watch: nothing new")


def cmd_health(app: App) -> None:
    issue = app.gh.create_issue(f"Weekly dbt health review {date.today().isoformat()}",
                                "dbt-agent is reviewing pipeline health. The report will be posted here.",
                                ["health-report"])
    app.start(issue["number"], f"health #{issue['number']}", prompts.health(issue))


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="dbt_agent")
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("issue").add_argument("--number", type=int, required=True)
    for mode in ("comment", "review", "watch", "health"):
        sub.add_parser(mode)
    args = parser.parse_args(argv)

    app = App(load())
    if args.mode == "issue":
        cmd_issue(app, args.number)
    elif args.mode == "comment":
        cmd_comment(app)
    elif args.mode == "review":
        cmd_review(app)
    elif args.mode == "watch":
        cmd_watch(app)
    elif args.mode == "health":
        cmd_health(app)
    return 0


if __name__ == "__main__":
    sys.exit(main())
