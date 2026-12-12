-- =============================================================================
-- 01_infra.sql  —  one-time setup. Run as ACCOUNTADMIN (Snowsight worksheet or
--   snow sql -f setup/01_infra.sql -c <connection>)
-- =============================================================================
USE ROLE ACCOUNTADMIN;

-- ---------- Role ----------
CREATE ROLE IF NOT EXISTS DBT_ROLE;
GRANT ROLE DBT_ROLE TO ROLE SYSADMIN;
-- Grant to your own user so you can develop/deploy as DBT_ROLE:
SET MY_USER = CURRENT_USER();
GRANT ROLE DBT_ROLE TO USER IDENTIFIER($MY_USER);

-- ---------- Warehouse ----------
CREATE WAREHOUSE IF NOT EXISTS DBT_WH
  WAREHOUSE_SIZE = XSMALL
  AUTO_SUSPEND = 60
  AUTO_RESUME = TRUE
  INITIALLY_SUSPENDED = TRUE;
GRANT USAGE, OPERATE ON WAREHOUSE DBT_WH TO ROLE DBT_ROLE;

-- ---------- Database & schemas ----------
-- DBT     : holds the DBT PROJECT object, tasks and the alert procedure
-- STAGING / MARTS / SNAPSHOTS are created by dbt itself (prod target)
CREATE DATABASE IF NOT EXISTS ANALYTICS;
CREATE SCHEMA IF NOT EXISTS ANALYTICS.DBT;
GRANT OWNERSHIP ON DATABASE ANALYTICS TO ROLE DBT_ROLE COPY CURRENT GRANTS;
GRANT OWNERSHIP ON SCHEMA ANALYTICS.DBT TO ROLE DBT_ROLE COPY CURRENT GRANTS;

-- ---------- Source data (shared sample DB) ----------
-- On trial accounts SNOWFLAKE_SAMPLE_DATA already exists. If it doesn't:
--   CREATE DATABASE SNOWFLAKE_SAMPLE_DATA FROM SHARE SFC_SAMPLES.SAMPLE_DATA;
GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE_SAMPLE_DATA TO ROLE DBT_ROLE;

-- ---------- Task privileges ----------
GRANT EXECUTE TASK ON ACCOUNT TO ROLE DBT_ROLE;

-- ---------- Email notifications (for failure alerts) ----------
-- Recipients must be users in this account with a VERIFIED email address.
CREATE NOTIFICATION INTEGRATION IF NOT EXISTS DBT_EMAIL_INT
  TYPE = EMAIL
  ENABLED = TRUE;
GRANT USAGE ON INTEGRATION DBT_EMAIL_INT TO ROLE DBT_ROLE;

-- ---------- OPTIONAL: let Snowflake run `dbt deps` itself ----------
-- Not needed if you run `dbt deps` locally before `snow dbt deploy`
-- (the dbt_packages/ folder is then uploaded with the project).
-- CREATE OR REPLACE NETWORK RULE ANALYTICS.DBT.DBT_HUB_RULE
--   MODE = EGRESS TYPE = HOST_PORT
--   VALUE_LIST = ('hub.getdbt.com', 'codeload.github.com');
-- CREATE OR REPLACE EXTERNAL ACCESS INTEGRATION DBT_HUB_EAI
--   ALLOWED_NETWORK_RULES = (ANALYTICS.DBT.DBT_HUB_RULE) ENABLED = TRUE;
-- GRANT USAGE ON INTEGRATION DBT_HUB_EAI TO ROLE DBT_ROLE;
