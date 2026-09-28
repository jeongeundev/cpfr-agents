"""ADK entry point: `uv run adk web agents` or `uv run adk run agents/retailer` from the repo root."""

from cpfr.retailer.agent import agent_from_env

root_agent = agent_from_env()
