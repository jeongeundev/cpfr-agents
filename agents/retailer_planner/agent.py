"""ADK entry point: `uv run adk web agents` or `uv run adk run agents/retailer_planner` from the repo root."""

from cpfr.retailer.planner import planner_from_env

root_agent = planner_from_env()
