# dbt on Snowflake, run by an AI agent with human approvals

This repo has two parts:
1. **`projects/tpch_pipeline`**: an end-to-end dbt pipeline that runs entirely inside Snowflake (described below).
2. **`agent/` + `agents/`**: an AI agent (Claude Managed Agents) that does the dbt work: change requests, fixing
   failed runs, onboarding new source tables, weekly health reviews and bootstrapping whole new projects. It works
   in a capped sandbox and stops for a human at every gate (see [The dbt agent](#the-dbt-agent)).

```
.claude/skills/dbt-snowflake-conventions/  rules the agent follows (also useful for humans)
agents/dbt-agent/                          agent definition + environment, synced with `ant apply`
agent/                                     Python orchestrator (runs in GitHub Actions) + tests
platform/setup/                            account-level SQL (run by an admin, by hand)
projects/<name>/                           one dbt project each; setup/NN_*.sql = its Snowflake objects
.github/                                   CI, gated deploy, agent triggers, issue forms
```

## The TPC-H pipeline

An end-to-end pipeline that runs entirely inside Snowflake, built on
**dbt Projects on Snowflake** and **Snowflake Tasks**. It uses two sources:
- **History:** the sample database `SNOWFLAKE_SAMPLE_DATA.TPCH_SF1`, with 1.5M orders and 6M line items.
- **Live feed:** a simulated upstream system that drops Parquet files of new orders, line items and customer changes every hour.

```
 :00  RAW.GENERATE_FEED(500)  ──►  @RAW.LANDING/{orders,lineitems,customer_updates}/*.parquet
                                              │
 :15  Task LOAD_RAW  ── COPY INTO (only files not loaded yet) ──► RAW.ORDERS / LINEITEMS / CUSTOMER_UPDATES
        └─ CHECK_SOURCE_FRESHNESS   dbt source freshness (warn 2h, error 6h)
             └─ RUN_DBT_BUILD       dbt build --target prod
      finalizer NOTIFY_DBT_RESULT   emails if any task in the run failed

dbt layers
  STAGING       stg_tpch__*  (history)        stg_feed__*  (feed, carries _loaded_at)
  INTERMEDIATE  int_orders, int_line_items  = history UNION feed
                int_customers               = base customer + latest feed update
                int_order_items_enriched    (ephemeral: joins + amounts)
  MARTS         fct_order_items  incremental MERGE on _loaded_at (only new rows)
                fct_orders, dim_customers, dim_parts, fct_revenue_by_region_month
  SNAPSHOTS     customers_snapshot  SCD2: every feed change becomes a new version
```

### Prerequisites
- A Snowflake account. On a trial, use ACCOUNTADMIN for the one-time setup.
- Use the project venv: `.\.venv\Scripts\Activate.ps1`. It has dbt 1.10 and Snowflake CLI 3.x.
- Use key-pair auth (no browser, no password):
  1. Generate a key pair, for example with `openssl genrsa 2048 | openssl pkcs8 -topk8 -nocrypt -out ~/.snowflake/keys/rsa_key.p8`, then `openssl rsa -in ~/.snowflake/keys/rsa_key.p8 -pubout`.
  2. In Snowsight, run `ALTER USER <you> SET RSA_PUBLIC_KEY='<public key body>';`.
  3. Save a connection with `snow connection add`, using authenticator `SNOWFLAKE_JWT` and your `private_key_file`. Below, `<conn>` means `-c <that connection name>`.
- **Never commit the private key.** Keep it outside the repo.

### Setup (one time, in order)
```powershell
snow sql <conn> --role ACCOUNTADMIN -f platform/setup/01_infra.sql             # role, warehouse, DB, grants, email integration
snow sql <conn> --role DBT_ROLE -f projects/tpch_pipeline/setup/02_raw_feed.sql  # RAW schema, stage, tables, generator + loader procs
CALL ANALYTICS.RAW.GENERATE_FEED(500); CALL ANALYTICS.RAW.LOAD_RAW();            # seed one batch (via snow sql -q)
cd projects/tpch_pipeline; dbt deps; dbt parse                                   # local validation, no connection needed
snow dbt deploy tpch_pipeline --source . <conn> --role DBT_ROLE --database ANALYTICS --schema DBT
#   then: EXECUTE DBT PROJECT ANALYTICS.DBT.TPCH_PIPELINE ARGS='build --full-refresh --target prod';
snow sql <conn> --role DBT_ROLE -f setup/03_schedule.sql -D "alert_email=you@example.com"  # hourly task graph + alert
```

### Day-to-day
| Task | SQL / command |
|---|---|
| Drop a new batch now | `CALL ANALYTICS.RAW.GENERATE_FEED(500);` |
| Run the whole pipeline now | `EXECUTE TASK ANALYTICS.DBT.LOAD_RAW;` |
| Run dbt only (prod) | `EXECUTE DBT PROJECT ANALYTICS.DBT.TPCH_PIPELINE ARGS='build --target prod';` |
| Dev build (DEV_* schemas) | `... ARGS='build'` |
| Rebuild the incremental fact from scratch | `... ARGS='build --select fct_order_items+ --full-refresh --target prod'` |
| Change models | Edit, run `dbt parse`, then `snow dbt deploy ...` again |
| **Pause the demo (stop spend)** | `ALTER TASK ANALYTICS.RAW.GENERATE_FEED_HOURLY SUSPEND; ALTER TASK ANALYTICS.DBT.LOAD_RAW SUSPEND;` |
| Task runs | `SELECT * FROM TABLE(ANALYTICS.INFORMATION_SCHEMA.TASK_HISTORY()) WHERE database_name='ANALYTICS' ORDER BY scheduled_time DESC;` |
| dbt logs | Snowsight → Monitoring → dbt Projects |

**Cost:** the XS warehouse wakes twice an hour and stays up about 4 minutes in total, counting the 60-second auto-suspend. That comes to roughly 1.5–2 credits a day. Suspend the two tasks above when you aren't using it.

### Environments
`macros/generate_schema_name.sql` routes the output by target:
- `prod` builds into `STAGING`, `INTERMEDIATE`, `MARTS` and `SNAPSHOTS`.
- `dev` (the default) builds into `DEV_STAGING`, `DEV_INTERMEDIATE` and so on.
- `agent` and `ci` build into `AGENT_*` and `CI_*` with the agent's capped sandbox role.

All targets read the same `RAW` tables.

### Swapping the simulator for a real source
1. Point an external stage at your S3, Azure or GCS bucket, or use a connector, and replace `GENERATE_FEED`.
2. Keep `LOAD_RAW`, or switch to Snowpipe auto-ingest. Keep the `_loaded_at` column; the incremental logic and freshness checks depend on it.
3. Add `stg_<source>__*` models and union them into the `int_*` models.

## The dbt agent

### How it works
```
GitHub issue / comment / schedule ──► GitHub Actions runs `python -m dbt_agent <mode>` (holds all secrets)
                                          │  starts a Claude Managed Agents session (repo cloned in a sandbox)
                                          │  and answers its custom tools:
                                          │    snowflake_query   read-only SQL as DBT_AGENT_ROLE
                                          │    dbt_dev           deploy the agent's branch, dbt build into AGENT_*
                                          │    pipeline_status   task history + dbt logs
                                          │    open_pull_request / create_issue / ask_human
                                          ▼
                          branch agent/<issue>-<slug> + pull request
                                          ▼
 ci.yml (required): unit tests + dbt build into CI_* ──► YOU approve the PR (GitHub emails you)
                                          ▼ merge
 deploy.yml: setup SQL ──► YOU approve `snowflake-infra` ──► dbt deploy + build ──► YOU approve `production`
```
The agent never holds a privileged credential. Snowflake keys stay on the Actions runner; the agent's own role
can read sources and prod, and can only build into its `AGENT_*` schemas on `AGENT_WH`, which a resource monitor
suspends after 3 credits a day. Each session also has a dollar budget (`AGENT_SESSION_BUDGET_CENTS`, default $5).

| Trigger | What the agent does |
|---|---|
| Issue labeled `dbt-agent` ("dbt-agent request" form) | Implements the change, tests it in its sandbox, opens a PR |
| Issue form "New dbt project" (`new-dbt-project`) | Profiles the source and writes a whole `projects/<name>/` incl. setup + schedule SQL |
| `agent-watch.yml`, hourly at :35 | Failed task run → `pipeline-failure` issue + fix PR. New table in `RAW` → onboarding PR |
| `agent-health.yml`, Mondays | Health report issue (freshness, test trends, credits, slow models) |
| Comment `/agent <text>` on an agent issue or PR | Resumes the same session with your reply |
| "Request changes" review on an agent PR | Resumes the session to revise the PR |

Only people with write access to the repo can trigger it.

### Approval map
| Action | Gate |
|---|---|
| Read sources/prod, edit code, build in `AGENT_*` | none: sandbox, capped by role + resource monitor |
| Unclear requirement | agent asks in a comment (`ask_human`); you reply `/agent ...` |
| Merge to `main` | PR approval + green `ci` check (branch protection) |
| Any DDL/DML outside the sandbox | only as `projects/<p>/setup/NN_*.sql` in a PR, run after `snowflake-infra` approval |
| Prod deploy / build | `production` environment approval |
| Prod full refresh | `full-refresh` label on the PR + `production` approval |
| Account-level changes (`platform/setup/`) | run by an admin, by hand |

### Setup (one time)
1. **Snowflake.** As ACCOUNTADMIN, run `platform/setup/02_agent_access.sql`. Generate one key pair per service user
   (see Prerequisites above) and register each public key:
   `ALTER USER DBT_AGENT_SVC SET RSA_PUBLIC_KEY='...';` (same for `DBT_DEPLOY_SVC`, `DBT_INFRA_SVC`).
2. **Anthropic.** Create an API key in the Claude Console. Install the CLI
   (`go install github.com/anthropics/anthropic-cli/v2/cmd/ant@latest`), then from the repo root run
   `ant apply --dry-run agents` and `ant apply agents`. Commit the `claude-lock.json` it writes.
3. **GitHub App** (Settings → Developer settings → GitHub Apps → New): name it e.g. `dbt-agent-bot`, no webhook,
   repository permissions *Contents*, *Issues*, *Pull requests*: Read and write; *Metadata*: Read. Generate a private
   key, then install the app on this repository only. A bot account opens the PRs so that you can approve them.
4. **Repository secrets:** `ANTHROPIC_API_KEY`, `APP_ID`, `APP_PRIVATE_KEY`, `SNOWFLAKE_ACCOUNT`
   (`ORGNAME-ACCOUNTNAME`), `SF_AGENT_KEY`, `SF_DEPLOY_KEY`, `SF_INFRA_KEY` (the PEM private keys).
   **Variables:** `ALERT_EMAIL`, and optionally `ANTHROPIC_WORKSPACE` (for trace links).
5. **Environments:** create `production` and `snowflake-infra`, each with yourself as required reviewer.
6. **Branch protection on `main`:** require a pull request with 1 approval and the `ci / dbt` status check.

### Local development
```powershell
cd agent; python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python -m pytest -q
```
