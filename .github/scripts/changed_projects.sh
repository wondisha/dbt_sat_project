#!/usr/bin/env bash
# Usage: changed_projects.sh <base-sha> <head-sha>
# Prints the names of projects/<name>/ folders touched between two commits.
set -euo pipefail
git diff --name-only "$1" "$2" -- 'projects/*' | cut -d/ -f2 | sort -u | while read -r p; do
  [ -f "projects/$p/dbt_project.yml" ] && echo "$p"
done
