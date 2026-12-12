-- =============================================================================
-- 03_schedule.sql  —  run AFTER 02_raw_feed.sql and `snow dbt deploy`.
--
--   snow sql -c <conn> -f projects/tpch_pipeline/setup/03_schedule.sql -D "alert_email=you@example.com"
--   (must be a VERIFIED email of a user in the account)
--
--   :00  RAW.GENERATE_FEED_HOURLY   simulated source system drops files
--   :15  DBT.LOAD_RAW               COPY INTO raw tables             (root)
--          └─ CHECK_SOURCE_FRESHNESS  dbt source freshness
--               └─ RUN_DBT_BUILD      dbt build (models+tests+snapshot)
--        DBT.NOTIFY_DBT_RESULT      finalizer: email if anything failed
--
-- Cost note: DBT_WH (XS) wakes ~twice an hour for ~1 min. Suspend with the
-- commands at the bottom when you are not using the demo.
-- =============================================================================
USE ROLE DBT_ROLE;
USE WAREHOUSE DBT_WH;
USE SCHEMA ANALYTICS.DBT;

-- ---------- Tear down previous graph (safe to re-run) ----------
ALTER TASK IF EXISTS ANALYTICS.DBT.LOAD_RAW SUSPEND;
ALTER TASK IF EXISTS ANALYTICS.DBT.RUN_DBT_BUILD SUSPEND;
DROP TASK IF EXISTS ANALYTICS.DBT.NOTIFY_DBT_RESULT;
DROP TASK IF EXISTS ANALYTICS.DBT.RUN_DBT_BUILD;
DROP TASK IF EXISTS ANALYTICS.DBT.CHECK_SOURCE_FRESHNESS;
DROP TASK IF EXISTS ANALYTICS.DBT.LOAD_RAW;

-- ---------- Failure alert procedure ----------
CREATE OR REPLACE PROCEDURE ANALYTICS.DBT.NOTIFY_ON_DBT_FAILURE(RUN_GROUP_ID STRING, RECIPIENT STRING)
RETURNS STRING
LANGUAGE SQL
EXECUTE AS CALLER
AS
$$
DECLARE
    failed_count INTEGER DEFAULT 0;
    details      STRING  DEFAULT '';
BEGIN
    SELECT COUNT(*),
           COALESCE(LISTAGG(NAME || ': ' || COALESCE(ERROR_MESSAGE, 'unknown error'), '\n'), '')
      INTO :failed_count, :details
      FROM TABLE(ANALYTICS.INFORMATION_SCHEMA.TASK_HISTORY(
               SCHEDULED_TIME_RANGE_START => DATEADD('day', -1, CURRENT_TIMESTAMP()),
               RESULT_LIMIT => 1000))
     WHERE GRAPH_RUN_GROUP_ID = :RUN_GROUP_ID
       AND STATE = 'FAILED';

    IF (failed_count > 0) THEN
        CALL SYSTEM$SEND_EMAIL(
            'DBT_EMAIL_INT',
            :RECIPIENT,
            'dbt pipeline FAILED: ANALYTICS.DBT.TPCH_PIPELINE',
            'One or more tasks failed in run group ' || :RUN_GROUP_ID || ':\n\n' || :details ||
            '\n\nSee Snowsight > Monitoring > Task History / dbt Projects for full logs.');
        RETURN 'FAILED - alert sent';
    END IF;
    RETURN 'SUCCEEDED';
END;
$$;

-- ---------- Simulated upstream (independent of the pipeline) ----------
CREATE OR REPLACE TASK ANALYTICS.RAW.GENERATE_FEED_HOURLY
    WAREHOUSE = DBT_WH
    SCHEDULE = 'USING CRON 0 * * * * UTC'
    COMMENT = 'Simulated source system: drops a batch of files every hour'
AS
    CALL ANALYTICS.RAW.GENERATE_FEED(500);

-- ---------- Pipeline graph ----------
CREATE TASK ANALYTICS.DBT.LOAD_RAW
    WAREHOUSE = DBT_WH
    SCHEDULE = 'USING CRON 15 * * * * UTC'
    USER_TASK_TIMEOUT_MS = 1800000
    COMMENT = 'Ingest new files from @RAW.LANDING'
AS
    CALL ANALYTICS.RAW.LOAD_RAW();

CREATE TASK ANALYTICS.DBT.CHECK_SOURCE_FRESHNESS
    WAREHOUSE = DBT_WH
    AFTER ANALYTICS.DBT.LOAD_RAW
AS
    EXECUTE DBT PROJECT ANALYTICS.DBT.TPCH_PIPELINE ARGS = 'source freshness --target prod';

CREATE TASK ANALYTICS.DBT.RUN_DBT_BUILD
    WAREHOUSE = DBT_WH
    USER_TASK_TIMEOUT_MS = 3600000
    AFTER ANALYTICS.DBT.CHECK_SOURCE_FRESHNESS
AS
    EXECUTE DBT PROJECT ANALYTICS.DBT.TPCH_PIPELINE ARGS = 'build --target prod';

CREATE TASK ANALYTICS.DBT.NOTIFY_DBT_RESULT
    WAREHOUSE = DBT_WH
    FINALIZE = ANALYTICS.DBT.LOAD_RAW
AS
    CALL ANALYTICS.DBT.NOTIFY_ON_DBT_FAILURE(
        SYSTEM$TASK_RUNTIME_INFO('CURRENT_TASK_GRAPH_RUN_GROUP_ID'),
        '<% alert_email %>');

-- Resume children/finalizer first, root last.
ALTER TASK ANALYTICS.DBT.NOTIFY_DBT_RESULT RESUME;
ALTER TASK ANALYTICS.DBT.RUN_DBT_BUILD RESUME;
ALTER TASK ANALYTICS.DBT.CHECK_SOURCE_FRESHNESS RESUME;
ALTER TASK ANALYTICS.DBT.LOAD_RAW RESUME;
ALTER TASK ANALYTICS.RAW.GENERATE_FEED_HOURLY RESUME;

-- ---------- Handy commands ----------
-- Run pipeline now:   EXECUTE TASK ANALYTICS.DBT.LOAD_RAW;
-- New batch now:      CALL ANALYTICS.RAW.GENERATE_FEED(500);
-- Pause everything:   ALTER TASK ANALYTICS.RAW.GENERATE_FEED_HOURLY SUSPEND;
--                     ALTER TASK ANALYTICS.DBT.LOAD_RAW SUSPEND;
-- Recent runs:
--   SELECT name, state, return_value, error_message, scheduled_time
--   FROM TABLE(ANALYTICS.INFORMATION_SCHEMA.TASK_HISTORY())
--   WHERE database_name = 'ANALYTICS'
--   ORDER BY scheduled_time DESC LIMIT 20;
