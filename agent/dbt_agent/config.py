"""Runtime configuration, read from environment variables (GitHub Actions secrets/vars)."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str | None = None, *, required: bool = False) -> str:
    value = os.environ.get(name) or default  # empty (unset GitHub var) falls back to the default
    if required and not value:
        raise RuntimeError(f"Missing required environment variable {name}")
    return value or ""


def repo_root() -> Path:
    """The checked-out repository root (GITHUB_WORKSPACE in Actions)."""
    if os.environ.get("GITHUB_WORKSPACE"):
        return Path(os.environ["GITHUB_WORKSPACE"])
    return Path(__file__).resolve().parents[2]


def _lock_ids() -> tuple[str, str]:
    """Agent and environment IDs written by `ant apply` into claude-lock.json."""
    lock = repo_root() / "claude-lock.json"
    agent_id = env_id = ""
    if lock.exists():
        resources = json.loads(lock.read_text(encoding="utf-8")).get("resources", {})
        for path, entry in resources.items():
            norm = path.replace("\\", "/")
            if norm.endswith("agents/dbt-agent/agent.md"):
                agent_id = entry.get("id", "")
            elif norm.endswith("agents/dbt-agent/environment.yaml"):
                env_id = entry.get("id", "")
    return agent_id, env_id


@dataclass(frozen=True)
class Config:
    # Anthropic
    agent_id: str
    environment_id: str
    session_budget_cents: str
    workspace_path: str  # for trace links
    # GitHub (tokens come from github_app.TokenProvider)
    github_repository: str  # owner/repo
    bot_login: str
    # Snowflake (agent sandbox identity)
    sf_account: str
    sf_agent_user: str
    sf_agent_key_file: str
    sf_database: str = "ANALYTICS"
    sf_agent_role: str = "DBT_AGENT_ROLE"
    sf_agent_warehouse: str = "AGENT_WH"
    sf_agent_project_schema: str = "DBT_AGENT"
    sf_prod_project_schema: str = "DBT"
    default_project: str = "tpch_pipeline"
    # Tool binaries (dbt and snow live in separate venvs: their pins conflict)
    dbt_bin: str = field(default_factory=lambda: os.environ.get("DBT_BIN") or shutil.which("dbt") or "dbt")
    snow_bin: str = field(default_factory=lambda: os.environ.get("SNOW_BIN") or shutil.which("snow") or "snow")

    @property
    def repo_url(self) -> str:
        return f"https://github.com/{self.github_repository}"


def load() -> Config:
    lock_agent, lock_env = _lock_ids()
    return Config(
        agent_id=_env("AGENT_ID", lock_agent, required=True),
        environment_id=_env("ENVIRONMENT_ID", lock_env, required=True),
        session_budget_cents=_env("AGENT_SESSION_BUDGET_CENTS", "500"),
        workspace_path=_env("ANTHROPIC_WORKSPACE", "default"),
        github_repository=_env("GITHUB_REPOSITORY", required=True),
        bot_login=_env("AGENT_BOT_LOGIN", "dbt-agent-bot[bot]"),
        sf_account=_env("SNOWFLAKE_ACCOUNT", required=True),
        sf_agent_user=_env("SF_AGENT_USER", "DBT_AGENT_SVC"),
        sf_agent_key_file=_env("SF_AGENT_KEY_FILE", required=True),
        default_project=_env("DEFAULT_DBT_PROJECT", "tpch_pipeline"),
    )
