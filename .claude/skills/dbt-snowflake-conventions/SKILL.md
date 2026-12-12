---
name: dbt-snowflake-conventions
description: House rules for every dbt project in this repo (layering, naming, tests, incremental patterns, schemas, Snowflake deploy flow, where DDL goes). Read before creating or changing any dbt model, source, test, snapshot, setup SQL or schedule.
---

# dbt on Snowflake: house conventions

## Repo layout
```
projects/<project_name>/          one dbt project per folder (dbt Projects on Snowflake)
  dbt_project.yml  profiles.yml  packages.yml
  models/staging/<source>/        _<source>__sources.yml, _<source>__models.yml, stg_<source>__<entity>.sql
  models/intermediate/            int_<entity>_<verb>.sql, _int__models.yml
  models/marts/<domain>/          dim_*.sql, fct_*.sql, _<domain>__models.yml
  snapshots/  tests/  macros/
  setup/NN_*.sql                  ALL Snowflake DDL/DML for the project (applied after human approval)
platform/setup/NN_*.sql           account-level infra (roles, warehouses, integrations)
```
Use `projects/tpch_pipeline` as the reference implementation and copy its patterns.

## Layering (never skip a layer)
| Layer | Materialization | Rules |
|---|---|---|
| staging | view | 1:1 with a source table. Rename to snake_case business names, cast types, add surrogate keys (`dbt_utils.generate_surrogate_key`). No joins, no business logic. |
| intermediate | ephemeral (or view when reused by several marts or snapshots) | Joins, unions of history and feed, dedupe, derived amounts. |
| marts | table (incremental for large facts) | `dim_*` one row per entity, `fct_*` one row per event or grain. Business-ready column names. |
| snapshots | snapshot (check or timestamp) | SCD2 for mutable entities. |

## Naming
- Models: `stg_<source>__<entity>`, `int_<entity>[_<verb>]`, `dim_<entity>`, `fct_<event>`.
- Keys: `<entity>_key`. Booleans: `is_` / `has_`. Dates: `_date`. Timestamps: `_at`. Amounts: `_amount`.
- SQL style: lowercase keywords, CTEs named after what they hold, a final `select` from the last CTE.

## Tests (minimum per model)
- Every primary key: `unique` + `not_null`.
- Every foreign key in a mart: `relationships`.
- Enumerations: `accepted_values`. Amounts: `dbt_utils.accepted_range` where a bound is known.
- Facts: at least one singular reconciliation test against the source (see `tests/assert_order_totals_match_line_items.sql`).
- Put generic-test arguments at the top level of the test, not under `arguments:`; Snowflake runs dbt 1.9.

## Sources and incrementals
- Raw feed tables carry `_loaded_at` (TIMESTAMP_NTZ, UTC). Declare `loaded_at_field: _loaded_at` with freshness `warn_after: 2h`, `error_after: 6h`.
- Incremental facts use `unique_key` + `merge` and filter `where _loaded_at > (select coalesce(max(_loaded_at), '1900-01-01') from {{ this }})`.
- A historical backfill unioned in gets `'1900-01-01'::timestamp_ntz as _loaded_at`.

## Targets and schemas
`macros/generate_schema_name.sql`: the `prod` target writes to custom schemas as-is (`STAGING`, `MARTS`, ...). Every other target prefixes them (`AGENT_MARTS`, `CI_MARTS`, `DEV_MARTS`).
- The agent builds ONLY with `--target agent` (role `DBT_AGENT_ROLE`, warehouse `AGENT_WH`, hard credit cap).
- `ci` is for pull-request checks. `prod` is only ever run by the approved deploy workflow.

## Snowflake specifics
- Deploy with `snow dbt deploy <name> --source projects/<name>`; run with `EXECUTE DBT PROJECT <db>.<schema>.<name> ARGS='build --target <t>'`.
- `profiles.yml` must exist in each project, with blank account/user and no secrets.
- Scheduling: Snowflake Tasks graph `LOAD_RAW -> CHECK_SOURCE_FRESHNESS -> RUN_DBT_BUILD` with a finalizer `NOTIFY_DBT_RESULT` (see `projects/tpch_pipeline/setup/03_schedule.sql`). Personal values such as email addresses are `<% var %>` template variables, never literals.

## Hard rules
1. Never push to `main`. Work on a branch `agent/<issue-number>-<slug>` and open a PR.
2. Any CREATE/ALTER/DROP/GRANT/INSERT/UPDATE/DELETE against Snowflake outside your AGENT_* schemas goes in `setup/NN_*.sql` in the PR. Never run it yourself.
3. Never use `--full-refresh` on prod or resize warehouses yourself. Note it in the PR and add the `full-refresh` label request in the PR body.
4. Before opening a PR, `dbt_dev build` must pass on the agent target for the models you touched and everything downstream (`--select <model>+`).
5. Never commit secrets, account identifiers, usernames or personal email addresses.
