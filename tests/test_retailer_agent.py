"""The ADK agent is built from policy-gated tools only, without calling the model."""

import importlib
import inspect
import sys
from pathlib import Path

import pytest
from google.adk.agents import LlmAgent

from cpfr.retailer import agent as retailer_agent

TOOL_NAMES = {"list_own_products", "own_chain_weekly", "own_segment_weekly", "own_store_weekly", "category_weekly"}
AGENTS_DIR = Path(__file__).parents[1] / "agents"


def _tool_names(a: LlmAgent) -> set[str]:
    return {t.__name__ for t in a.tools}


def test_agent_has_exactly_the_five_tools(retailer_data_dir):
    a = retailer_agent.build_agent("KELLOGG", retailer_data_dir, as_of="2011-01-26")
    assert isinstance(a, LlmAgent)
    assert _tool_names(a) == TOOL_NAMES
    for tool in a.tools:
        params = set(inspect.signature(tool).parameters)
        assert not params & {"requester", "as_of", "data_dir"}


def test_instruction_carries_no_data(retailer_data_dir, retailer_products):
    a = retailer_agent.build_agent("KELLOGG", retailer_data_dir)
    assert "KELLOGG" in a.instruction
    for desc in retailer_products.description:
        assert desc not in a.instruction
    for upc in retailer_products.upc:
        assert str(upc) not in a.instruction
    # Formatted once, so no ADK state placeholders remain.
    assert "{" not in a.instruction


def test_env_requires_requester(monkeypatch):
    monkeypatch.delenv("CPFR_REQUESTER", raising=False)
    with pytest.raises(RuntimeError, match="CPFR_REQUESTER"):
        retailer_agent.agent_from_env()


def test_env_configures_agent(monkeypatch, retailer_data_dir):
    monkeypatch.setenv("CPFR_REQUESTER", "KELLOGG")
    monkeypatch.setenv("CPFR_DATA_DIR", str(retailer_data_dir))
    monkeypatch.setenv("CPFR_AS_OF", "2011-01-26")
    monkeypatch.setenv("CPFR_MODEL", "gemini-test-model")
    a = retailer_agent.agent_from_env()
    assert a.model == "gemini-test-model"
    tools = {t.__name__: t for t in a.tools}
    rows = tools["own_chain_weekly"]()["rows"]
    assert rows and max(r["week_end_date"] for r in rows) <= "2011-01-26"


def test_adk_entry_point_exposes_root_agent(monkeypatch, retailer_data_dir):
    monkeypatch.setenv("CPFR_REQUESTER", "KELLOGG")
    monkeypatch.setenv("CPFR_DATA_DIR", str(retailer_data_dir))
    monkeypatch.syspath_prepend(str(AGENTS_DIR))
    sys.modules.pop("retailer.agent", None)
    module = importlib.import_module("retailer.agent")
    assert isinstance(module.root_agent, LlmAgent)
    assert _tool_names(module.root_agent) == TOOL_NAMES
    sys.modules.pop("retailer.agent", None)
    sys.modules.pop("retailer", None)
