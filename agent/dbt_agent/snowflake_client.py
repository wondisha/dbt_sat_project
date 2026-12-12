"""Snowflake access for the agent's tools, always as the sandboxed DBT_AGENT_ROLE.

The private key stays on the orchestrator host; the agent's sandbox never sees it.
"""

from __future__ import annotations

import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

import snowflake.connector

from .config import Config


class Snowflake:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self._conn = None

    def _connect(self):
        if self._conn is None or self._conn.is_closed():
            self._conn = snowflake.connector.connect(
                account=self.cfg.sf_account,
                user=self.cfg.sf_agent_user,
                authenticator="SNOWFLAKE_JWT",
                private_key_file=self.cfg.sf_agent_key_file,
                role=self.cfg.sf_agent_role,
                warehouse=self.cfg.sf_agent_warehouse,
                database=self.cfg.sf_database,
                session_parameters={"STATEMENT_TIMEOUT_IN_SECONDS": 900, "QUERY_TAG": "dbt-agent"},
            )
        return self._conn

    @contextmanager
    def cursor(self):
        # The connector is not safe for concurrent use; tool calls may run in parallel threads.
        with self._lock:
            cur = self._connect().cursor(snowflake.connector.DictCursor)
            try:
                yield cur
            finally:
                cur.close()

    def query(self, sql: str, params=None, max_rows: int = 100) -> tuple[list[dict], bool]:
        """Run SQL; return (rows, truncated)."""
        with self.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchmany(max_rows + 1) if cur.description else []
        return rows[:max_rows], len(rows) > max_rows

    def snow(self, *args: str, cwd: Path | None = None, timeout: int = 900) -> subprocess.CompletedProcess:
        """Run the Snowflake CLI with a temporary key-pair connection as the agent role."""
        cmd = [
            self.cfg.snow_bin, *args,
            "-x", "--account", self.cfg.sf_account, "--user", self.cfg.sf_agent_user,
            "--authenticator", "SNOWFLAKE_JWT", "--private-key-file", self.cfg.sf_agent_key_file,
            "--role", self.cfg.sf_agent_role, "--warehouse", self.cfg.sf_agent_warehouse,
            "--database", self.cfg.sf_database, "--schema", self.cfg.sf_agent_project_schema,
        ]
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace")
