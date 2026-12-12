#!/usr/bin/env bash
# Run the Snowflake CLI with a temporary key-pair connection.
# Needs: SNOW_BIN, SNOWFLAKE_ACCOUNT, SF_USER, SF_ROLE, SF_WAREHOUSE, SF_KEY_FILE; optional SF_SCHEMA.
set -euo pipefail
: "${SF_KEY_FILE:?No Snowflake key. Add the SF_AGENT_KEY / SF_DEPLOY_KEY / SF_INFRA_KEY repository secret for this job.}"
: "${SNOWFLAKE_ACCOUNT:?Add the SNOWFLAKE_ACCOUNT repository secret.}"
exec "$SNOW_BIN" "$@" -x \
  --account "$SNOWFLAKE_ACCOUNT" --user "$SF_USER" --authenticator SNOWFLAKE_JWT \
  --private-key-file "$SF_KEY_FILE" --role "$SF_ROLE" --warehouse "$SF_WAREHOUSE" \
  --database ANALYTICS --schema "${SF_SCHEMA:-DBT}"
