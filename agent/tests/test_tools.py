"""Offline tests for the agent's guards and parsers (no Snowflake, GitHub or Anthropic calls)."""

from pathlib import Path

import pytest
import yaml

from dbt_agent import tools, watch
from dbt_agent.github_client import find_marker, marker

REPO = Path(__file__).resolve().parents[2]


# ----------------------------------------------------------------------------- SQL guard
@pytest.mark.parametrize("sql", [
    "select 1",
    "  WITH a AS (select 1) select * from a;",
    "show tables in schema analytics.raw",
    "describe table analytics.raw.orders",
    "-- note\nselect * from t",
    "/* hi */ explain select 1",
])
def test_read_only_sql_allowed(sql):
    assert tools.check_read_only_sql(sql)


@pytest.mark.parametrize("sql", [
    "",
    "create table x (a int)",
    "drop table analytics.marts.fct_orders",
    "insert into t values (1)",
    "select 1; drop table t",
    "/* select */ delete from t",
    "-- select\nupdate t set a = 1",
    "grant role sysadmin to user x",
    "call analytics.raw.generate_feed(10)",
])
def test_read_only_sql_rejected(sql):
    with pytest.raises(tools.ToolError):
        tools.check_read_only_sql(sql)


# ----------------------------------------------------------------------------- dbt args guard
@pytest.mark.parametrize("args", ["build --select stg_orders+", "test -s fct_orders", "parse", "run --full-refresh -s x"])
def test_dbt_args_allowed(args):
    assert tools.check_dbt_args(args) == args


@pytest.mark.parametrize("args", [
    "",
    "build --target prod",
    "build -t prod",
    "build --target=prod",
    "run --profiles-dir /tmp",
    "build --project-dir ../x",
    "run-operation drop_everything",
    "debug",
    "build --select x' ; drop table y; --",
    "build\n--target prod",
    "build --vars {a: b}\\",
])
def test_dbt_args_rejected(args):
    with pytest.raises(tools.ToolError):
        tools.check_dbt_args(args)


# ----------------------------------------------------------------------------- branch / project
@pytest.mark.parametrize("branch", ["agent/12-monthly-revenue", "agent/fix/3-null-keys", "agent/v1.2"])
def test_branch_allowed(branch):
    assert tools.check_branch(branch) == branch


@pytest.mark.parametrize("branch", ["main", "feature/x", "agent/../main", "agent/", "agent/x y", "agent/$(id)", ""])
def test_branch_rejected(branch):
    with pytest.raises(tools.ToolError):
        tools.check_branch(branch)


def test_project_guard():
    assert tools.check_project("tpch_pipeline")
    for bad in ["../x", "TPCH", "1abc", "a-b", ""]:
        with pytest.raises(tools.ToolError):
            tools.check_project(bad)


# ----------------------------------------------------------------------------- output shaping
def test_cap_keeps_head_and_tail():
    text = "A" * 10_000 + "B" * 10_000
    out = tools.cap(text, limit=1_000)
    assert out.startswith("A") and out.endswith("B")
    assert "characters omitted" in out
    assert len(out) < 1_200


def test_summarize_dbt_log_keeps_errors_and_tail():
    lines = [f"ok line {i}" for i in range(200)]
    lines[50] = "12:00:01  Database Error in model fct_orders (models/marts/fct_orders.sql)"
    lines[51] = "  invalid identifier 'ORDER_TOTAL'"
    out = tools.summarize_dbt_log("\n".join(lines))
    assert "Database Error in model fct_orders" in out
    assert "invalid identifier" in out
    assert "ok line 199" in out
    assert "ok line 10\n" not in out


# ----------------------------------------------------------------------------- session markers
def test_marker_roundtrip():
    texts = ["no marker", f"PR opened\n{marker('sesn_abc123', 7)}", "later", f"x {marker('sesn_new456', 7)}"]
    assert find_marker(texts) == ("sesn_new456", 7)
    assert find_marker(["nothing here"]) is None


def test_marker_without_issue():
    assert find_marker(["<!-- dbt-agent:session=sesn_x1 -->"]) == ("sesn_x1", None)


# ----------------------------------------------------------------------------- watcher helpers
def test_declared_raw_tables_from_repo():
    declared = watch.declared_raw_tables(REPO)
    assert {"ORDERS", "LINEITEMS", "CUSTOMER_UPDATES"} <= declared


def test_declared_raw_tables_ignores_other_schemas(tmp_path):
    models = tmp_path / "projects" / "p" / "models"
    models.mkdir(parents=True)
    (models / "src.yml").write_text(yaml.safe_dump({"version": 2, "sources": [
        {"name": "raw", "schema": "raw", "tables": [{"name": "returns"}, {"name": "x", "identifier": "X_TBL"}]},
        {"name": "tpch", "schema": "TPCH_SF1", "tables": [{"name": "orders"}]},
    ]}))
    (models / "broken.yml").write_text("sources: [unclosed")
    assert watch.declared_raw_tables(tmp_path) == {"RETURNS", "X_TBL"}


def test_failure_issue_body_escapes_pipes():
    body = watch.failure_issue_body("grp1", [{"SCHEMA_NAME": "DBT", "NAME": "RUN_DBT_BUILD",
                                              "ERROR_MESSAGE": "a|b\nc", "SCHEDULED_TIME": "2026-12-12"}])
    assert "grp1" in body and "a/b c" in body


# ----------------------------------------------------------------------------- agent definition
def test_agent_frontmatter_parses_and_tools_exist():
    text = (REPO / "agents" / "dbt-agent" / "agent.md").read_text(encoding="utf-8")
    _, front, body = text.split("---", 2)
    spec = yaml.safe_load(front)
    custom = {t["name"] for t in spec["tools"] if t.get("type") == "custom"}
    assert custom == set(tools.TOOLS)
    assert spec["model"]["id"] == "claude-opus-5-5"
    assert body.strip()
