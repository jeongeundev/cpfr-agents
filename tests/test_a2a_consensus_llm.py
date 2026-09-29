"""Live Gemini as the retailer planner asking for a consensus. Skipped without GOOGLE_API_KEY / GEMINI_API_KEY.

The planner agent (real model) is asked in plain words to run the consensus forecast; the
manufacturer side is the real A2A server with the scripted responder model, connected
in-process, so only the planner's tool choice is under test. Pass/fail is judged from the audit
logs and saved files, never from the model's wording.
"""

import asyncio
import json
import os

import httpx
import pytest
from fakes import ScriptedLlm, has_tool_result
from google.adk.runners import InMemoryRunner
from google.genai import types
from test_a2a_consensus_flow import AS_OF, NAME, mixed_dir  # noqa: F401
from test_a2a_reverse_flow import TOKEN, TOKENS, URL, answer_template

from cpfr.manufacturer import audit as m_audit
from cpfr.manufacturer import server
from cpfr.retailer import audit as r_audit
from cpfr.retailer import planner

pytestmark = [
    pytest.mark.llm,
    pytest.mark.skipif(
        not (os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")), reason="no Gemini API key"
    ),
]


def _lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_planner_runs_the_consensus_when_asked(mixed_dir):  # noqa: F811
    # Per task: call the tool the template names, then answer briefly after its result.
    manufacturer = ScriptedLlm(respond=lambda req: "done" if has_tool_result(req) else answer_template(req))

    async def go():
        app = server.create_app(mixed_dir, as_of=AS_OF, model=manufacturer, tokens=TOKENS)
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), timeout=120)
        try:
            agent = planner.build_planner_agent(mixed_dir, URL, TOKEN, NAME, as_of=AS_OF, http_client=http)
            runner = InMemoryRunner(agent=agent, app_name="cpfr_planner_llm")
            session = await runner.session_service.create_session(app_name="cpfr_planner_llm", user_id="planner")
            msg = types.Content(
                role="user",
                parts=[types.Part(text="Run the consensus forecast with the manufacturer for the next 13 weeks.")],
            )
            async for _ in runner.run_async(user_id="planner", session_id=session.id, new_message=msg):
                pass
        finally:
            await http.aclose()
            await app.state.request_handler.aclose()

    asyncio.run(go())

    pushes = [l for l in _lines(r_audit.audit_path(mixed_dir)) if l["request"] == "consensus_push"]
    assert len(pushes) >= 1 and all(l["requester"] == NAME and l["decision"] == "allow" for l in pushes)
    saved = sorted((mixed_dir / "retailer" / "consensus").glob("*.json"))
    assert len(saved) == len(pushes)
    received = sorted((mixed_dir / "manufacturer" / "consensus").glob("*.json"))
    assert [p.name for p in received] == [p.name for p in saved]
    for r_path, m_path in zip(saved, received):
        record = json.loads(r_path.read_text())
        assert record["delivered"] is True
        assert record["cells"] == json.loads(m_path.read_text())["cells"]
    assert any(l["request"] == "consensus_receive" and l["decision"] == "allow"
               for l in _lines(m_audit.audit_path(mixed_dir)))
