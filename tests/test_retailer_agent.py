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


# --- task context through a real ADK run (fake model, no network) -----------

from google.adk.models.base_llm import BaseLlm  # noqa: E402
from google.adk.models.llm_response import LlmResponse  # noqa: E402
from google.genai import types  # noqa: E402


class _StoreLevelModel(BaseLlm):
    """Calls own_store_weekly once with the UPC named in the user text, then answers."""

    async def generate_content_async(self, llm_request, stream=False):
        last = llm_request.contents[-1]
        if any(p.function_response for p in last.parts):
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="waiting for approval")]))
            return
        upc = int(last.parts[0].text)
        call = types.FunctionCall(name="own_store_weekly", args={"upcs": [upc]})
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=call)]))


@pytest.mark.parametrize("thread_pool", [False, True])
def test_task_context_reaches_tools_through_adk_without_mixing(retailer_data_dir, thread_pool):
    import asyncio

    from google.adk.agents.run_config import RunConfig, ToolThreadPoolConfig
    from google.adk.runners import InMemoryRunner

    from cpfr.retailer import approvals, tools

    a = retailer_agent.build_agent("KELLOGG", retailer_data_dir, model=_StoreLevelModel(model="fake"))
    runner = InMemoryRunner(agent=a, app_name="retailer")
    config = RunConfig(tool_thread_pool_config=ToolThreadPoolConfig() if thread_pool else None)

    async def turn(task_id, upc):
        session = await runner.session_service.create_session(app_name="retailer", user_id="KELLOGG")
        with tools.task_context(task_id) as results:
            message = types.Content(role="user", parts=[types.Part(text=str(upc))])
            async for _ in runner.run_async(
                user_id="KELLOGG", session_id=session.id, new_message=message, run_config=config
            ):
                await asyncio.sleep(0)
        return results

    async def main():
        return await asyncio.gather(*(turn(f"task-{i}", 1001 + i % 2) for i in range(4)))

    all_results = asyncio.run(main())
    for i, results in enumerate(all_results):
        [item] = results
        assert item["request"] == "own_store_weekly" and item["params"]["upcs"] == [1001 + i % 2]
        [record] = approvals.for_task(retailer_data_dir, f"task-{i}")
        assert record["approval_id"] == item["approval_id"]
        assert record["params"]["upcs"] == [1001 + i % 2]
