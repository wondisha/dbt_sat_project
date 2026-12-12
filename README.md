# TPC-H dbt pipeline — native in Snowflake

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

## Prerequisites
- A Snowflake account. On a trial, use ACCOUNTADMIN for the one-time setup.
- Use the project venv: `.\.venv\Scripts\Activate.ps1`. It has dbt 1.10 and Snowflake CLI 3.x.
- Use key-pair auth (no browser, no password):
  1. Generate a key pair, for example with `openssl genrsa 2048 | openssl pkcs8 -topk8 -nocrypt -out ~/.snowflake/keys/rsa_key.p8`, then `openssl rsa -in ~/.snowflake/keys/rsa_key.p8 -pubout`.
  2. In Snowsight, run `ALTER USER <you> SET RSA_PUBLIC_KEY='<public key body>';`.
  3. Save a connection with `snow connection add`, using authenticator `SNOWFLAKE_JWT` and your `private_key_file`. Below, `<conn>` means `-c <that connection name>`.
- **Never commit the private key.** Keep it outside the repo.

## Setup (one time, in order)
```powershell
snow sql <conn> --role ACCOUNTADMIN -f setup/01_infra.sql    # role, warehouse, DB, grants, email integration
snow sql <conn> --role DBT_ROLE     -f setup/02_raw_feed.sql # RAW schema, stage, tables, generator + loader procs
CALL ANALYTICS.RAW.GENERATE_FEED(500); CALL ANALYTICS.RAW.LOAD_RAW();   # seed one batch (via snow sql -q)
dbt deps; dbt parse                                          # local validation, no connection needed
snow dbt deploy tpch_pipeline --source . <conn> --role DBT_ROLE --database ANALYTICS --schema DBT
#   then: EXECUTE DBT PROJECT ANALYTICS.DBT.TPCH_PIPELINE ARGS='build --full-refresh --target prod';
snow sql <conn> --role DBT_ROLE -f setup/03_schedule.sql -D "alert_email=you@example.com"  # hourly task graph + alert
```

## Day-to-day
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

## Environments
`macros/generate_schema_name.sql` routes the output by target:
- `prod` builds into `STAGING`, `INTERMEDIATE`, `MARTS` and `SNAPSHOTS`.
- `dev` (the default) builds into `DEV_STAGING`, `DEV_INTERMEDIATE` and so on.

Both targets read the same `RAW` tables.

## Swapping the simulator for a real source
1. Point an external stage at your S3, Azure or GCS bucket, or use a connector, and replace `GENERATE_FEED`.
2. Keep `LOAD_RAW`, or switch to Snowpipe auto-ingest. Keep the `_loaded_at` column; the incremental logic and freshness checks depend on it.
3. Add `stg_<source>__*` models and union them into the `int_*` models.
