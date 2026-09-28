"""The manufacturer ADK agent is built from its six tools only, without calling the model."""

import importlib
import sys
from pathlib import Path

import pandas as pd
import pytest
from google.adk.agents import LlmAgent

from cpfr.manufacturer import agent as manufacturer_agent

TOOL_NAMES = {
    "list_own_products",
    "get_promo_plan",
    "get_shipments",
    "ask_retailer",
    "check_retailer_request",
    "cancel_retailer_request",
}
AGENTS_DIR = Path(__file__).parents[1] / "agents"
ENV = ("CPFR_RETAILER_URL", "CPFR_RETAILER_TOKEN", "CPFR_AS_OF", "CPFR_DATA_DIR", "CPFR_MODEL")


@pytest.fixture
def mfr_dir(tmp_path):
    out = tmp_path / "manufacturer"
    out.mkdir()
    pd.DataFrame(
        {
            "upc": [1001, 1002],
            "description": ["FLAKES", "LOOPS"],
            "manufacturer": ["ACME FOODS", "ACME FOODS"],
            "category": ["COLD CEREAL", "COLD CEREAL"],
            "sub_category": ["ADULT", "KIDS"],
            "product_size": ["12 OZ", "10 OZ"],
        }
    ).to_parquet(out / "products.parquet")
    weeks = pd.date_range("2011-01-05", periods=4, freq="7D")
    pd.DataFrame(
        [(u, w, 1, 12) for u in (1001, 1002) for w in weeks], columns=["upc", "week_end_date", "cases", "units"]
    ).to_parquet(out / "shipments.parquet")
    pd.DataFrame(
        [(u, w, 0.5, 0.0, 0.25, 0.1) for u in (1001, 1002) for w in weeks],
        columns=["upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"],
    ).to_parquet(out / "promo_plan.parquet")
    return tmp_path


@pytest.fixture
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _tool_names(a: LlmAgent) -> set[str]:
    return {t.__name__ for t in a.tools}


def test_agent_has_exactly_the_six_tools(mfr_dir):
    a = manufacturer_agent.build_agent(mfr_dir, "http://retailer.test", "tok", as_of="2011-01-26")
    assert isinstance(a, LlmAgent)
    assert _tool_names(a) == TOOL_NAMES


def test_instruction_carries_no_data_and_no_braces(mfr_dir):
    a = manufacturer_agent.build_agent(mfr_dir, "http://retailer.test", "secret-token", as_of="2011-01-26")
    text = a.instruction
    assert "{" not in text and "}" not in text
    for value in ("FLAKES", "LOOPS", "ACME FOODS", "1001", "1002", "2011", "secret-token", "retailer.test"):
        assert value not in text
    for name in ("ask_retailer", "check_retailer_request", "cancel_retailer_request", "results", "request_id"):
        assert name in text


@pytest.mark.parametrize("missing", ["CPFR_RETAILER_URL", "CPFR_RETAILER_TOKEN"])
def test_env_requires_url_and_token(clean_env, mfr_dir, missing):
    clean_env.setenv("CPFR_DATA_DIR", str(mfr_dir))
    for name in ("CPFR_RETAILER_URL", "CPFR_RETAILER_TOKEN"):
        if name != missing:
            clean_env.setenv(name, "x")
    with pytest.raises(RuntimeError, match=missing):
        manufacturer_agent.agent_from_env()


def test_env_configures_agent(clean_env, mfr_dir):
    clean_env.setenv("CPFR_RETAILER_URL", "http://retailer.test")
    clean_env.setenv("CPFR_RETAILER_TOKEN", "tok")
    clean_env.setenv("CPFR_DATA_DIR", str(mfr_dir))
    clean_env.setenv("CPFR_AS_OF", "2011-01-12")
    clean_env.setenv("CPFR_MODEL", "gemini-test-model")
    a = manufacturer_agent.agent_from_env()
    assert a.model == "gemini-test-model"
    rows = {t.__name__: t for t in a.tools}["get_shipments"]()
    assert max(r["week_end_date"] for r in rows) == "2011-01-19"  # as_of + 7 days


def test_default_model_matches_retailer(clean_env, mfr_dir):
    from cpfr.retailer.agent import DEFAULT_MODEL

    clean_env.setenv("CPFR_RETAILER_URL", "http://retailer.test")
    clean_env.setenv("CPFR_RETAILER_TOKEN", "tok")
    clean_env.setenv("CPFR_DATA_DIR", str(mfr_dir))
    assert manufacturer_agent.agent_from_env().model == DEFAULT_MODEL


def test_adk_entry_point_exposes_root_agent(clean_env, mfr_dir):
    clean_env.setenv("CPFR_RETAILER_URL", "http://retailer.test")
    clean_env.setenv("CPFR_RETAILER_TOKEN", "tok")
    clean_env.setenv("CPFR_DATA_DIR", str(mfr_dir))
    clean_env.syspath_prepend(str(AGENTS_DIR))
    sys.modules.pop("manufacturer.agent", None)
    sys.modules.pop("manufacturer", None)
    module = importlib.import_module("manufacturer.agent")
    assert isinstance(module.root_agent, LlmAgent)
    assert _tool_names(module.root_agent) == TOOL_NAMES
    sys.modules.pop("manufacturer.agent", None)
    sys.modules.pop("manufacturer", None)


def test_adk_can_declare_every_tool_without_config_arguments(mfr_dir):
    import inspect

    from google.adk.tools import FunctionTool

    a = manufacturer_agent.build_agent(mfr_dir, "http://retailer.test", "tok")
    for f in a.tools:
        params = set(inspect.signature(f).parameters)
        assert not params & {"token", "retailer_url", "as_of", "data_dir", "http_client"}
        decl = FunctionTool(f)._get_declaration()
        assert decl.name == f.__name__
        schema = decl.parameters_json_schema or {"properties": {}}
        assert set(schema["properties"]) == params
