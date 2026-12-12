"""Kickoff events (task message + outcome rubric) for each mode.

Each PR-producing mode kicks off with a user.message carrying the task, then a
user.define_outcome whose rubric a separate grader checks before the session
ends. A clarifying question via ask_human satisfies the outcome for now,
because the decision belongs to the human.
"""

from __future__ import annotations

ASK_HUMAN_CLAUSE = (
    "- EXCEPTION: if the agent found that a decision genuinely belongs to the human (an ambiguous business "
    "definition, a naming choice, a trade-off or something irreversible), posted the question with ask_human "
    "and ended its turn, the outcome is satisfied for now. Do not grade the other criteria in that case.\n"
)

PR_CRITERIA = """\
- Changes follow `.claude/skills/dbt-snowflake-conventions/SKILL.md`: layering, naming, YAML docs for new models and columns, and tests (unique + not_null on every primary key, relationships on mart foreign keys).
- Work is committed on a pushed branch named `agent/{issue}-<slug>`; nothing was pushed to main.
- The latest pushed commit was built with the dbt_dev tool on the agent target, selecting the changed models and everything downstream (`--select <model>+`), and that run reported ERROR=0 with no failing tests.
- Any Snowflake DDL/DML the change needs is written in `projects/<project>/setup/NN_*.sql` (or `platform/setup/`) and was NOT executed by the agent. The PR has the `needs-infra` label if such SQL was added.
- A pull request is open via open_pull_request. Its body follows the template (What & why with `Closes #{issue}`, Changes, Validation with real PASS/ERROR counts and query results, Deploy notes, Risks & rollback).
- The PR contains no unrelated changes, no secrets, and no account identifiers or personal email addresses.
"""


def _events(task: str, description: str, rubric: str, max_iterations: int = 4) -> list[dict]:
    return [
        {"type": "user.message", "content": [{"type": "text", "text": task}]},
        {
            "type": "user.define_outcome",
            "description": description,
            "rubric": {"type": "text", "content": rubric},
            "max_iterations": max_iterations,
        },
    ]


def request(issue: dict, default_project: str) -> list[dict]:
    n = issue["number"]
    task = f"""New request from GitHub issue #{n}: **{issue['title']}**

{issue.get('body') or '(no description)'}

Unless the issue names another project, work in `projects/{default_project}`. Follow your workflow: understand,
query the data, change on a branch `agent/{n}-<slug>`, build with dbt_dev until green, then open a PR."""
    rubric = f"# Change request #{n} rubric\n{ASK_HUMAN_CLAUSE}" + PR_CRITERIA.format(issue=n) + (
        "- The change does what issue #{n} asks, and the PR explains any assumption the agent made.\n".format(n=n)
    )
    return _events(task, f"Implement issue #{n} as a reviewed, tested pull request", rubric)


def bootstrap(issue: dict) -> list[dict]:
    n = issue["number"]
    task = f"""Bootstrap a NEW dbt project from GitHub issue #{n}: **{issue['title']}**

{issue.get('body') or '(no description)'}

Copy the structure and conventions of `projects/tpch_pipeline` into `projects/<project_name>/`: dbt_project.yml,
profiles.yml (dev/agent/ci/prod targets), packages.yml, macros/generate_schema_name.sql, sources for every
source table, staging for each, sensible intermediate and marts models with tests, a README, and `setup/` SQL for
the project's schemas, raw objects and its task schedule. Personal values such as alert emails must be
`<% var %>` template variables. Profile the source with snowflake_query before designing the models."""
    rubric = f"# New project #{n} rubric\n{ASK_HUMAN_CLAUSE}" + PR_CRITERIA.format(issue=n) + """\
- `projects/<project_name>/` is a complete dbt project: it parses, has sources with freshness where a load timestamp exists, staging for every source table, and at least one mart with tests.
- `projects/<project_name>/setup/` holds ordered SQL to create everything the project needs in Snowflake, plus a task schedule modelled on `projects/tpch_pipeline/setup/03_schedule.sql`, with no literal personal values.
- `projects/<project_name>/README.md` lists the order in which to apply the setup files and how to run the project.
- The full project builds with dbt_dev (`build`) on the agent target with ERROR=0.
"""
    return _events(task, f"Bootstrap the new dbt project requested in #{n} as one PR", rubric, max_iterations=6)


def autofix(issue: dict, failure_summary: str, default_project: str) -> list[dict]:
    n = issue["number"]
    task = f"""The production pipeline failed. Tracking issue #{n}.

{failure_summary}

Diagnose it: call pipeline_status for details, then reproduce on a branch `agent/{n}-fix-<slug>` from main with
dbt_dev (project `{default_project}` unless the failure points elsewhere). Fix the root cause, verify, and open a PR.
If the cause is not in the code (bad source data, infrastructure or permissions), do not hide it. Explain it in
the PR, propose a guard or setup SQL, or use ask_human if a business decision is needed."""
    rubric = f"# Pipeline fix #{n} rubric\n{ASK_HUMAN_CLAUSE}" + PR_CRITERIA.format(issue=n) + """\
- The PR states the root cause, with evidence quoted from pipeline_status and/or dbt_dev output.
- The fix addresses that root cause. Tests were not deleted, disabled or loosened unless the PR justifies why the test itself was wrong.
- The previously failing step (model, test or freshness check) passes on the agent target after the fix.
"""
    return _events(task, f"Fix the pipeline failure tracked in #{n}", rubric)


def onboard(issue: dict, tables: list[str], default_project: str) -> list[dict]:
    n = issue["number"]
    listing = "\n".join(f"- {t}" for t in tables)
    task = f"""New tables appeared in ANALYTICS.RAW that no dbt source declares (tracking issue #{n}):
{listing}

Onboard them into `projects/{default_project}`: profile every column (type, null %, distinct count, sample values,
candidate keys, load timestamp), add them to a sources YAML (with loaded_at_field + freshness if `_loaded_at`
exists), and create a staging model with tests for each. Build with dbt_dev and open a PR on a branch
`agent/{n}-onboard-<slug>`. In the PR, propose (but do not build) how they should feed intermediate and mart models."""
    rubric = f"# Source onboarding #{n} rubric\n{ASK_HUMAN_CLAUSE}" + PR_CRITERIA.format(issue=n) + """\
- Every listed table is declared as a source, with column descriptions grounded in the profiling results.
- Each table has a staging model whose primary key is tested unique + not_null, chosen from profiling evidence that the PR quotes.
- The PR includes a short profiling table (rows, columns, null rates of key columns) and a proposed integration path.
"""
    return _events(task, f"Onboard the new RAW tables listed in #{n}", rubric)


def health(issue: dict) -> list[dict]:
    n = issue["number"]
    task = f"""Run the weekly health review (tracking issue #{n}). Using snowflake_query and pipeline_status, check:
1. Source freshness and recent task-graph failures (7 days).
2. Test failures and warnings in recent dbt runs.
3. The slowest models and queries (SNOWFLAKE.ACCOUNT_USAGE or INFORMATION_SCHEMA query history if accessible).
4. Warehouse credit use (DBT_WH, AGENT_WH) where visible.
5. Coverage gaps: models without a primary-key test or without descriptions (read the repo).
Finish with a single report as your final message: findings ranked by impact, each with its evidence (numbers),
and a recommendation. Open PRs only for clearly safe, low-risk fixes, following your normal PR workflow.
If a data source is not visible to your role, say so instead of guessing."""
    rubric = f"""# Weekly health report #{n} rubric
- The final agent message is a report with sections: Freshness & failures, Tests, Performance, Cost, Coverage gaps, Recommendations.
- Every finding cites concrete evidence (a number, a model name or a run) from a query or the repo. Nothing is invented; inaccessible data is stated as such.
- Recommendations are ranked by impact and are specific (which model or test, what change).
- No production change was made; any PRs opened follow the normal PR standards.
"""
    return _events(task, f"Weekly health review report for #{n}", rubric, max_iterations=3)


def resume(thread: int, author: str, text: str) -> str:
    return f"Reply from @{author} on #{thread}:\n\n{text}\n\nContinue the task with this input."
