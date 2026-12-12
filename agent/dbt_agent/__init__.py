"""Orchestrator for the dbt-on-Snowflake Managed Agent.

Runs inside GitHub Actions (or locally). It starts Claude Managed Agent sessions,
executes the agent's custom tools with credentials the sandbox never sees, and
talks to GitHub, which is where every human approval happens.
"""
