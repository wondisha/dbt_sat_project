"""Detect work for the agent: failed pipeline runs and undeclared RAW tables."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .config import Config, repo_root
from .github_client import GitHub
from .snowflake_client import Snowflake

log = logging.getLogger("dbt_agent")

FAILURE_LABEL = "pipeline-failure"
ONBOARD_LABEL = "source-onboarding"
COOLDOWN = timedelta(hours=6)


def failed_run_groups(sf: Snowflake, cfg: Config, hours: int = 3) -> dict[str, list[dict]]:
    rows, _ = sf.query(
        f"""
        SELECT graph_run_group_id, name, schema_name, state, error_code, error_message, scheduled_time
        FROM TABLE({cfg.sf_database}.INFORMATION_SCHEMA.TASK_HISTORY(
               SCHEDULED_TIME_RANGE_START => DATEADD('hour', -{int(hours)}, CURRENT_TIMESTAMP()),
               RESULT_LIMIT => 1000))
        WHERE state = 'FAILED' AND name <> 'NOTIFY_DBT_RESULT'
        ORDER BY scheduled_time
        """,
        max_rows=500,
    )
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["GRAPH_RUN_GROUP_ID"] or f"single-{row['NAME']}", []).append(row)
    return groups


def _created_at(issue: dict) -> datetime:
    return datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00"))


def new_failures(sf: Snowflake, gh: GitHub, cfg: Config) -> list[tuple[str, list[dict]]]:
    """Failed run groups that need a new autofix session.

    A group already mentioned in an open failure issue is skipped. If a failure issue opened in the last
    COOLDOWN is still open, the new failure is added there as a comment instead of starting another agent
    session, because a persistent failure would otherwise spawn a new session every hour.
    """
    open_issues = gh.open_issues(FAILURE_LABEL)
    known = "\n".join(i.get("body") or "" for i in open_issues)
    recent = [i for i in open_issues if datetime.now(timezone.utc) - _created_at(i) < COOLDOWN]
    fresh = []
    for group_id, rows in failed_run_groups(sf, cfg).items():
        if group_id in known:
            continue
        if recent:
            gh.comment(recent[0]["number"], f"Still failing: run group `{group_id}`\n```json\n"
                                            f"{json.dumps(rows, default=str, indent=1)[:3000]}\n```")
            continue
        fresh.append((group_id, rows))
    return fresh[:1]  # at most one new autofix session per watcher run


def failure_issue_body(group_id: str, rows: list[dict]) -> str:
    lines = [f"The Snowflake task graph failed (run group `{group_id}`).", "", "| Task | Error |", "|---|---|"]
    for r in rows:
        msg = (r.get("ERROR_MESSAGE") or "").replace("\n", " ").replace("|", "/")[:300]
        lines.append(f"| {r.get('SCHEMA_NAME')}.{r.get('NAME')} | {msg} |")
    lines += ["", f"Scheduled: {rows[0].get('SCHEDULED_TIME')}", "", "dbt-agent will diagnose this and open a fix PR."]
    return "\n".join(lines)


def declared_raw_tables(root: Path | None = None) -> set[str]:
    """Table names that any project declares as sources in schema RAW."""
    declared: set[str] = set()
    for yml in (root or repo_root()).glob("projects/*/models/**/*.yml"):
        try:
            doc = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        for src in doc.get("sources", []) or []:
            if str(src.get("schema", "")).upper() != "RAW":
                continue
            for table in src.get("tables", []) or []:
                declared.add(str(table.get("identifier") or table.get("name")).upper())
    return declared


def undeclared_raw_tables(sf: Snowflake, gh: GitHub, cfg: Config) -> list[str]:
    rows, _ = sf.query(
        f"SELECT table_name FROM {cfg.sf_database}.INFORMATION_SCHEMA.TABLES "
        "WHERE table_schema = 'RAW' AND table_type = 'BASE TABLE' ORDER BY table_name",
        max_rows=500,
    )
    present = {r["TABLE_NAME"].upper() for r in rows}
    pending = "\n".join(i.get("body") or "" for i in gh.open_issues(ONBOARD_LABEL)).upper()
    return sorted(t for t in present - declared_raw_tables() if f"RAW.{t}" not in pending)
