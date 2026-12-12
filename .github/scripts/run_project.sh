#!/usr/bin/env bash
# Usage: run_project.sh <project> <object-suffix> <target> [extra dbt args]
# Deploys projects/<project> as ANALYTICS.$SF_SCHEMA.<PROJECT><suffix> and runs `dbt build` on <target>.
# Fails if the dbt run fails.
set -euo pipefail
project="$1"; suffix="$2"; target="$3"; shift 3
name="$(echo "$project" | tr '[:lower:]' '[:upper:]')${suffix}"
here="$(cd "$(dirname "$0")" && pwd)"
( cd "projects/$project" && "$DBT_BIN" deps --profiles-dir . && "$DBT_BIN" parse --profiles-dir . --target "$target" )
"$here/snow.sh" dbt deploy "$name" --source "projects/$project"
out="$("$here/snow.sh" sql --format json -q "EXECUTE DBT PROJECT ANALYTICS.${SF_SCHEMA:-DBT}.${name} ARGS='build --target ${target} $*'")"
echo "$out" | python -c 'import json,sys
rows=[r for chunk in json.load(sys.stdin) for r in (chunk if isinstance(chunk,list) else [chunk])]
row=rows[-1] if rows else {}
print(row.get("STDOUT",""))
sys.exit(0 if str(row.get("SUCCESS")).lower()=="true" else 1)'
