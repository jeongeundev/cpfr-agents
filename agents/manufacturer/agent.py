"""ADK entry point: `uv run adk web agents` or `uv run adk run agents/manufacturer` from the repo root."""

from cpfr.manufacturer.agent import agent_from_env

root_agent = agent_from_env()
