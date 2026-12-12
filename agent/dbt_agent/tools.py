"""The agent's custom tools. They run on the orchestrator host, never in the sandbox.

Guards here are defence in depth: the real boundary is the Snowflake role
(DBT_AGENT_ROLE can only write to schemas it owns) and GitHub branch protection.
"""

from __future__ import annotations

import base64
import json
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config, repo_root
from .github_client import GitHub, marker
from .snowflake_client import Snowflake

MAX_TOOL_CHARS = 15_000


class ToolError(Exception):
    """A problem the agent can fix (bad input); returned to it as an error result."""


# --------------------------------------------------------------------------- guards
_READ_ONLY = re.compile(r"^(select|with|show|describe|desc|explain|list|ls)\b", re.IGNORECASE)
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT = re.compile(r"--[^\n]*")

DBT_COMMANDS = {"build", "run", "test", "compile", "seed", "snapshot", "ls", "list", "parse", "show", "source"}
FORBIDDEN_DBT_FLAGS = {"--target", "-t", "--profiles-dir", "--project-dir", "--profile", "--state", "--defer"}
_BRANCH = re.compile(r"^agent/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$")
_PROJECT = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def check_read_only_sql(sql: str) -> str:
    stripped = _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", sql or "")).strip().rstrip(";").strip()
    if not stripped:
        raise ToolError("Empty SQL.")
    if ";" in stripped:
        raise ToolError("Send exactly one statement per call.")
    if not _READ_ONLY.match(stripped):
        raise ToolError(
            "Only read-only statements (SELECT, WITH, SHOW, DESCRIBE, EXPLAIN, LIST) are allowed. "
            "Put DDL/DML in projects/<p>/setup/NN_*.sql in your PR instead."
        )
    return stripped


def check_dbt_args(args: str) -> str:
    args = (args or "").strip()
    if not args or len(args) > 500:
        raise ToolError("args must be a dbt command, 1-500 characters.")
    if "'" in args or "\\" in args or "\n" in args:
        raise ToolError("args may not contain single quotes, backslashes or newlines.")
    tokens = shlex.split(args)
    if tokens[0] not in DBT_COMMANDS:
        raise ToolError(f"dbt command must be one of {sorted(DBT_COMMANDS)}.")
    for tok in tokens:
        if tok.split("=", 1)[0] in FORBIDDEN_DBT_FLAGS:
            raise ToolError(f"{tok} is not allowed; the target is always 'agent'.")
    return args


def check_branch(branch: str) -> str:
    if not branch or ".." in branch or not _BRANCH.match(branch):
        raise ToolError("branch must look like agent/<issue>-<slug> (letters, digits, . _ - /).")
    return branch


def check_project(project: str) -> str:
    if not project or not _PROJECT.match(project):
        raise ToolError("project must be a folder name under projects/ (lowercase, digits, underscores).")
    return project


def cap(text: str, limit: int = MAX_TOOL_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = limit // 3
    return f"{text[:head]}\n\n... [{len(text) - limit} characters omitted] ...\n\n{text[-(limit - head):]}"


def summarize_dbt_log(stdout: str) -> str:
    """Keep error/warning context and the run summary from a dbt log."""
    lines = (stdout or "").splitlines()
    keep: set[int] = set()
    for i, line in enumerate(lines):
        if re.search(r"\b(ERROR|FAIL|WARN|Error|Compilation Error|Database Error|Runtime Error)\b", line):
            keep.update(range(max(0, i - 1), min(len(lines), i + 6)))
    keep.update(range(max(0, len(lines) - 25), len(lines)))
    picked, prev = [], -2
    for i in sorted(keep):
        if i != prev + 1:
            picked.append("...")
        picked.append(lines[i])
        prev = i
    return cap("\n".join(picked))


# --------------------------------------------------------------------------- context
@dataclass
class ToolContext:
    cfg: Config
    sf: Snowflake
    gh: GitHub
    thread_issue: int  # the GitHub issue/PR this session belongs to
    session_id: str = ""
    dbt_lock: threading.Lock = field(default_factory=threading.Lock)
    opened_prs: list[str] = field(default_factory=list)

    @property
    def trace_url(self) -> str:
        return f"https://platform.claude.com/workspaces/{self.cfg.workspace_path}/agents/sessions/{self.session_id}"


def _run(cmd: list[str], cwd: Path, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")


# --------------------------------------------------------------------------- tools
def snowflake_query(ctx: ToolContext, sql: str, max_rows: int = 100) -> str:
    statement = check_read_only_sql(sql)
    max_rows = max(1, min(int(max_rows or 100), 500))
    rows, truncated = ctx.sf.query(statement, max_rows=max_rows)
    out = json.dumps(rows, default=str, indent=None)
    note = f"\n(first {max_rows} rows shown; more exist)" if truncated else f"\n({len(rows)} rows)"
    return cap(out) + note


def dbt_dev(ctx: ToolContext, project: str, branch: str, args: str) -> str:
    project, branch, args = check_project(project), check_branch(branch), check_dbt_args(args)
    root = repo_root()
    with ctx.dbt_lock:  # one deploy+run at a time per orchestrator
        tmp = Path(tempfile.mkdtemp(prefix="dbt-agent-"))
        worktree = tmp / "wt"
        try:
            basic = base64.b64encode(f"x-access-token:{ctx.gh.tokens.token()}".encode()).decode()
            fetch = _run(["git", "-c", f"http.extraHeader=AUTHORIZATION: basic {basic}",
                          "fetch", "--depth", "50", f"https://github.com/{ctx.cfg.github_repository}.git",
                          f"+refs/heads/{branch}:refs/remotes/origin/{branch}"], cwd=root)
            if fetch.returncode:
                raise ToolError(f"Could not fetch {branch}. Did you push it?\n{fetch.stderr[-1500:]}")
            add = _run(["git", "worktree", "add", "--detach", str(worktree), f"origin/{branch}"], cwd=root)
            if add.returncode:
                raise ToolError(f"git worktree failed:\n{add.stderr[-1500:]}")
            proj_dir = worktree / "projects" / project
            if not (proj_dir / "dbt_project.yml").exists():
                raise ToolError(f"projects/{project}/dbt_project.yml not found on {branch}.")

            deps = _run([ctx.cfg.dbt_bin, "deps", "--profiles-dir", "."], cwd=proj_dir)
            if deps.returncode:
                return "dbt deps FAILED:\n" + cap(deps.stdout + deps.stderr)

            name = f"{project.upper()}_AGENT"
            deploy = ctx.sf.snow("dbt", "deploy", name, "--source", str(proj_dir), cwd=proj_dir)
            if deploy.returncode:
                return "snow dbt deploy FAILED:\n" + cap(deploy.stdout[-4000:] + deploy.stderr[-4000:])

            fqn = f"{ctx.cfg.sf_database}.{ctx.cfg.sf_agent_project_schema}.{name}"
            try:
                rows, _ = ctx.sf.query(f"EXECUTE DBT PROJECT {fqn} ARGS='{args} --target agent'", max_rows=1)
            except Exception as exc:  # dbt failures can surface as a statement error
                return f"dbt `{args}` FAILED on target agent:\n{cap(str(exc))}"
            row = rows[0] if rows else {}
            status = "PASSED" if str(row.get("SUCCESS")).lower() == "true" else "FAILED"
            exc_text = row.get("EXCEPTION")
            header = f"dbt `{args}` {status} on target agent (schemas AGENT_*), project {fqn}."
            if exc_text and str(exc_text) != "None":
                header += f"\nException: {exc_text}"
            return header + "\n\n" + summarize_dbt_log(str(row.get("STDOUT") or ""))
        finally:
            _run(["git", "worktree", "remove", "--force", str(worktree)], cwd=root)
            shutil.rmtree(tmp, ignore_errors=True)


def pipeline_status(ctx: ToolContext, hours: int = 24, only_failed: bool = True) -> str:
    hours = max(1, min(int(hours or 24), 168))
    rows, _ = ctx.sf.query(
        f"""
        SELECT name, schema_name, state, error_code, error_message, query_id,
               graph_run_group_id, scheduled_time, completed_time
        FROM TABLE({ctx.cfg.sf_database}.INFORMATION_SCHEMA.TASK_HISTORY(
               SCHEDULED_TIME_RANGE_START => DATEADD('hour', -{hours}, CURRENT_TIMESTAMP()),
               RESULT_LIMIT => 1000))
        WHERE {"state = 'FAILED'" if only_failed else "state <> 'SCHEDULED'"}
        ORDER BY scheduled_time DESC
        LIMIT 50
        """,
        max_rows=50,
    )
    parts = [f"Task runs in the last {hours}h ({'failed only' if only_failed else 'all'}): {len(rows)}",
             json.dumps(rows, default=str)]
    for row in rows[:3]:  # dbt logs for the most recent failed dbt steps
        if row.get("STATE") == "FAILED" and row.get("QUERY_ID") and row.get("NAME") in (
            "RUN_DBT_BUILD", "CHECK_SOURCE_FRESHNESS"
        ):
            try:
                log_rows, _ = ctx.sf.query("SELECT SYSTEM$GET_DBT_LOG(%s) AS LOG", (row["QUERY_ID"],), max_rows=1)
                parts.append(f"--- dbt log for {row['NAME']} ({row['QUERY_ID']}) ---\n"
                             + summarize_dbt_log(str(log_rows[0].get("LOG", ""))))
            except Exception as exc:
                parts.append(f"(dbt log for {row['QUERY_ID']} unavailable: {exc}. Reproduce with dbt_dev.)")
    return cap("\n\n".join(parts))


def open_pull_request(ctx: ToolContext, branch: str, title: str, body: str, labels: list[str] | None = None) -> str:
    branch = check_branch(branch)
    labels = sorted(set((labels or []) + ["dbt-agent"]))
    footer = f"\n\n---\n_Opened by dbt-agent for #{ctx.thread_issue}. [Session trace]({ctx.trace_url})_\n" \
             f"{marker(ctx.session_id, ctx.thread_issue)}"
    pr = ctx.gh.upsert_pr(branch, title, body + footer, labels)
    if pr["html_url"] not in ctx.opened_prs:
        ctx.opened_prs.append(pr["html_url"])
        if pr["number"] != ctx.thread_issue:
            ctx.gh.comment(ctx.thread_issue, f"Opened {pr['html_url']} for review.")
    return f"PR #{pr['number']} is open: {pr['html_url']} (labels: {', '.join(labels)}). A human will review it."


def create_issue(ctx: ToolContext, title: str, body: str, labels: list[str] | None = None) -> str:
    issue = ctx.gh.create_issue(title, body + f"\n\n_Filed by dbt-agent from #{ctx.thread_issue}._",
                                sorted(set((labels or []) + ["from-dbt-agent"])))
    return f"Created issue #{issue['number']}: {issue['html_url']}"


def ask_human(ctx: ToolContext, question: str) -> str:
    ctx.gh.comment(
        ctx.thread_issue,
        f"### dbt-agent needs your input\n\n{question}\n\n"
        f"Reply with a comment that starts with `/agent` (for example `/agent use option B`) to continue.\n"
        f"{marker(ctx.session_id, ctx.thread_issue)}",
    )
    return (f"Question posted on #{ctx.thread_issue}. End your turn now; this session resumes with the "
            f"human's reply as a new message.")


TOOLS = {
    "snowflake_query": snowflake_query,
    "dbt_dev": dbt_dev,
    "pipeline_status": pipeline_status,
    "open_pull_request": open_pull_request,
    "create_issue": create_issue,
    "ask_human": ask_human,
}


def call_tool(ctx: ToolContext, name: str, tool_input: dict) -> tuple[str, bool]:
    """Run a tool; return (text, is_error)."""
    fn = TOOLS.get(name)
    if fn is None:
        return f"Unknown tool {name}.", True
    try:
        return fn(ctx, **(tool_input or {})), False
    except ToolError as exc:
        return str(exc), True
    except TypeError as exc:
        return f"Bad arguments for {name}: {exc}", True
    except Exception as exc:  # report, don't crash the loop
        return f"{name} failed: {type(exc).__name__}: {cap(str(exc), 3000)}", True
