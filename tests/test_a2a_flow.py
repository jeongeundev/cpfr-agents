"""Both sides end to end: manufacturer tools/agent -> retailer A2A server -> policy -> results.

Everything is in-process and key-less: the manufacturer tools' injected httpx client reaches
the retailer app through httpx.ASGITransport (no port is opened), and both models are the
scripted fake from tests/fakes.py. One synthetic data dir holds both organizations' stores
(retailer/ from conftest, manufacturer/ built here) with the same UPCs and week grid; each side
reads only its own subdirectory. Each test runs its whole conversation in one event loop,
because a task waiting for approval keeps its producer alive on that loop.
"""

import asyncio
import contextlib
import json

import httpx
import pandas as pd
import pytest
from fakes import ScriptedLlm, call, has_tool_result, last_user_text
from google.adk.runners import InMemoryRunner
from google.genai import types

from conftest import RETAILER_WEEKS
from cpfr.manufacturer import tools as mtools
from cpfr.manufacturer.agent import build_agent as build_manufacturer_agent
from cpfr.retailer import approvals, audit, policy, server
from cpfr.retailer.tools import build_tools as build_retailer_tools

WEEK = [d.strftime("%Y-%m-%d") for d in RETAILER_WEEKS]
AS_OF = WEEK[3]
TOKEN = "tok-kellogg-secret"
TOKENS = {TOKEN: "KELLOGG", "tok-gm-secret": "GENERAL MI"}
URL = "http://retailer.test"
OWN_UPCS = [1001, 1002]

# Distinctive manufacturer-only values; none may ever reach the retailer model.
PROMO_DISCOUNT = 0.4321
PROMO_FEATURE = 0.8765
SHIPPED_UNITS = 987654
PLANNER_SECRET = "XYZZY-PLANNER-NOTE"


def _audit(data_dir):
    path = audit.audit_path(data_dir)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def flow_dir(retailer_data_dir):
    """retailer/ from conftest plus manufacturer/ (KELLOGG) on the same UPCs and Wednesday weeks."""
    out = retailer_data_dir / "manufacturer"
    out.mkdir()
    pd.DataFrame(
        {
            "upc": OWN_UPCS,
            "description": ["KELL FLAKES", "KELL LOOPS"],
            "manufacturer": ["KELLOGG", "KELLOGG"],
            "category": ["COLD CEREAL", "COLD CEREAL"],
            "sub_category": ["ADULT CEREAL", "KIDS CEREAL"],
            "product_size": ["12 OZ", "10 OZ"],
        }
    ).to_parquet(out / "products.parquet")
    pd.DataFrame(
        [(u, w, 40, SHIPPED_UNITS) for u in OWN_UPCS for w in RETAILER_WEEKS],
        columns=["upc", "week_end_date", "cases", "units"],
    ).to_parquet(out / "shipments.parquet")
    pd.DataFrame(
        [(u, w, PROMO_FEATURE, 0.0, 0.25, PROMO_DISCOUNT) for u in OWN_UPCS for w in RETAILER_WEEKS],
        columns=["upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"],
    ).to_parquet(out / "promo_plan.parquet")
    return retailer_data_dir


@contextlib.asynccontextmanager
async def _connected(data_dir, retailer_model, retailer_as_of=AS_OF):
    """An httpx client wired in-process to a fresh retailer app; drained on exit."""
    app = server.create_app(data_dir, as_of=retailer_as_of, model=retailer_model, tokens=TOKENS)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL, timeout=30)
    try:
        yield http
    finally:
        await http.aclose()
        await app.state.request_handler.aclose()


def _mtools(data_dir, http, as_of=AS_OF):
    return {f.__name__: f for f in mtools.build_tools(data_dir, URL, TOKEN, as_of=as_of, http_client=http)}


def _flow(data_dir, retailer_model, body, retailer_as_of=AS_OF, mfr_as_of=AS_OF):
    """Run `body(tools)` against the in-process retailer and return its result."""

    async def go():
        async with _connected(data_dir, retailer_model, retailer_as_of) as http:
            return await body(_mtools(data_dir, http, mfr_as_of))

    return asyncio.run(go())


def _model_input(requests) -> str:
    """Everything a model received: instruction and all contents, as one JSON string."""
    return json.dumps(
        [
            {
                "system": str(r.config.system_instruction) if r.config else None,
                "contents": [c.model_dump(mode="json", exclude_none=True) for c in r.contents],
            }
            for r in requests
        ]
    )


def _decisions(data_dir):
    return [(l["request"], l["decision"], l["reason"]) for l in _audit(data_dir)]


# --- a. chain request through the whole path ------------------------------------------------


def test_chain_request_returns_exactly_the_policy_result(flow_dir):
    args = {"upcs": [1001], "start": WEEK[0], "end": WEEK[3]}
    retailer = ScriptedLlm(script=[call("own_chain_weekly", **args), "here are your chain sales"])

    async def body(t):
        return await t["ask_retailer"]("own_chain_weekly", **args)

    reply = _flow(flow_dir, retailer, body)
    assert reply["status"] == "completed", reply
    assert reply["retailer_as_of"] == AS_OF and reply["as_of_mismatch"] is False and reply["dropped_rows"] == 0
    assert reply["text"] == "here are your chain sales"
    [line] = _audit(flow_dir)
    assert (line["requester"], line["request"], line["decision"]) == ("KELLOGG", "own_chain_weekly", "allow")
    assert line["rows"] > 0

    # The same call made directly on the retailer tools (outside any task) gives the same values.
    direct = {f.__name__: f for f in build_retailer_tools("KELLOGG", flow_dir, AS_OF)}["own_chain_weekly"](**args)
    [item] = reply["results"]
    assert (item["request"], item["params"]) == ("own_chain_weekly", {**args, "category": None})
    assert {k: v for k, v in item.items() if k not in ("request", "params")} == mtools._unproto(direct)
    assert len(item["rows"]) == line["rows"]


def test_wrong_token_fails_and_is_audited_without_the_token(flow_dir):
    retailer = ScriptedLlm(script=["never called"])

    async def go():
        async with _connected(flow_dir, retailer) as http:
            t = {f.__name__: f for f in mtools.build_tools(flow_dir, URL, "wrong-token", as_of=AS_OF, http_client=http)}
            asked = await t["ask_retailer"]("own_chain_weekly", upcs=[1001])
            checked = await t["check_retailer_request"]("00000000-0000-4000-8000-000000000000")
            return asked, checked

    asked, checked = asyncio.run(go())
    assert (asked["status"], asked["request_id"], asked["results"]) == ("failed", None, [])
    assert checked["status"] == "failed"
    assert retailer.requests == []
    lines = _audit(flow_dir)
    assert [(l["requester"], l["decision"], l["reason"]) for l in lines] == [(None, "deny", "unauthenticated")] * 2
    assert "wrong-token" not in audit.audit_path(flow_dir).read_text()


# --- b. store-level request: wait, owner approves, check, rows arrive once ------------------


def test_store_level_waits_for_owner_approval_then_releases_once(flow_dir, retailer_products, retailer_pos):
    args = {"upcs": [1001], "start": WEEK[1], "end": WEEK[3]}
    retailer = ScriptedLlm(script=[call("own_store_weekly", **args), "waiting for the owner's approval"])

    async def body(t):
        first = await t["ask_retailer"]("own_store_weekly", **args)
        assert first["status"] == "waiting_approval", first
        [item] = first["results"]
        assert (item["decision"], item["rows"]) == ("needs_approval", [])
        [record] = approvals.for_task(flow_dir, first["request_id"])
        assert record["approval_id"] == item["approval_id"] and record["requester"] == "KELLOGG"

        still = await t["check_retailer_request"](first["request_id"])
        assert still["status"] == "waiting_approval"

        assert approvals.transition(flow_dir, item["approval_id"], "approved") == (True, "approved")
        done = await t["check_retailer_request"](first["request_id"])
        again = await t["check_retailer_request"](first["request_id"])
        return first, done, again

    first, done, again = _flow(flow_dir, retailer, body)
    assert len(retailer.requests) == 2  # the checks never ran the retailer model
    assert done["status"] == "completed", done
    [item] = done["results"]
    approval_id = first["results"][0]["approval_id"]
    assert (item["decision"], item["reason"], item["approval_id"]) == ("allow", "owner_approved", approval_id)

    pos = retailer_pos[retailer_pos.week_end_date <= pd.Timestamp(AS_OF)]
    expected = policy.store_rows("KELLOGG", args, retailer_products, pos)
    assert item["rows"] == mtools._unproto(mtools._records(expected))
    assert {r["store_num"] for r in item["rows"]} == set(pos.store_num)
    assert {r["upc"] for r in item["rows"]} == {1001}

    assert again["status"] == "failed" and again["results"] == []
    assert approvals.get(flow_dir, approval_id)["state"] == "released"
    lines = _audit(flow_dir)
    assert [(l["decision"], l["reason"]) for l in lines] == [
        ("needs_approval", "store_level_requires_approval"),
        ("approved", "owner_approved"),
        ("allow", "owner_approved"),
    ]
    assert {l["requester"] for l in lines} == {"KELLOGG"}
    assert lines[-1]["rows"] == len(item["rows"])


# --- c. rejected and cancelled ----------------------------------------------------------------


def test_owner_rejection_ends_rejected(flow_dir):
    retailer = ScriptedLlm(script=[call("own_store_weekly", upcs=[1001]), "waiting"])

    async def body(t):
        first = await t["ask_retailer"]("own_store_weekly", upcs=[1001])
        approvals.transition(flow_dir, first["results"][0]["approval_id"], "rejected")
        return await t["check_retailer_request"](first["request_id"])

    reply = _flow(flow_dir, retailer, body)
    assert reply["status"] == "rejected", reply
    [item] = reply["results"]
    assert (item["decision"], item["reason"], item["rows"]) == ("deny", "owner_rejected", [])
    assert not any(l["decision"] == "allow" for l in _audit(flow_dir))


def test_cancel_ends_canceled_and_later_approval_releases_nothing(flow_dir):
    retailer = ScriptedLlm(script=[call("own_store_weekly", upcs=[1001]), "waiting"])

    async def body(t):
        first = await t["ask_retailer"]("own_store_weekly", upcs=[1001])
        canceled = await t["cancel_retailer_request"](first["request_id"])
        approval_id = first["results"][0]["approval_id"]
        late = approvals.transition(flow_dir, approval_id, "approved")
        after = await t["check_retailer_request"](first["request_id"])
        return approval_id, canceled, late, after

    approval_id, canceled, late, after = _flow(flow_dir, retailer, body)
    assert canceled["status"] == "canceled", canceled
    assert late == (False, "cancelled")
    assert approvals.get(flow_dir, approval_id)["state"] == "cancelled"
    assert after["status"] == "failed" and after["results"] == []
    assert not any(l["decision"] == "allow" for l in _audit(flow_dir))
    assert [(l["decision"], l["reason"]) for l in _audit(flow_dir)] == [
        ("needs_approval", "store_level_requires_approval"),
        ("cancelled", "requester_cancelled"),
    ]


# --- d. as_of mismatch -----------------------------------------------------------------------


def test_rows_after_own_as_of_are_dropped_on_mismatch(flow_dir):
    retailer = ScriptedLlm(script=[call("own_chain_weekly", upcs=[1001]), "done"])

    async def body(t):
        return await t["ask_retailer"]("own_chain_weekly", upcs=[1001])

    reply = _flow(flow_dir, retailer, body, retailer_as_of=WEEK[5], mfr_as_of=AS_OF)
    assert reply["status"] == "completed", reply
    assert reply["retailer_as_of"] == WEEK[5]
    assert reply["as_of_mismatch"] is True
    [line] = _audit(flow_dir)
    [item] = reply["results"]
    assert reply["dropped_rows"] > 0
    assert len(item["rows"]) + reply["dropped_rows"] == line["rows"]
    assert item["rows"] and max(r["week_end_date"] for r in item["rows"]) <= AS_OF


# --- e/f. the manufacturer ADK agent end to end ----------------------------------------------


def _run_manufacturer_agent(data_dir, manufacturer_model, retailer_model, question):
    async def go():
        async with _connected(data_dir, retailer_model) as http:
            agent = build_manufacturer_agent(data_dir, URL, TOKEN, as_of=AS_OF, model=manufacturer_model,
                                             http_client=http)
            runner = InMemoryRunner(agent=agent, app_name="cpfr_mfr_test")
            session = await runner.session_service.create_session(app_name="cpfr_mfr_test", user_id="planner")
            msg = types.Content(role="user", parts=[types.Part(text=question)])
            async for _ in runner.run_async(user_id="planner", session_id=session.id, new_message=msg):
                pass

    asyncio.run(go())


def _tool_response(request, name):
    """The response dict of the latest `name` function response in the request."""
    for content in reversed(request.contents):
        for part in content.parts or []:
            if part.function_response and part.function_response.name == name:
                return part.function_response.response
    return None


def test_manufacturer_agent_sends_only_the_template(flow_dir):
    ask = {"request": "own_chain_weekly", "upcs": [1001], "start": WEEK[0], "end": WEEK[3]}
    manufacturer = ScriptedLlm(script=[call("ask_retailer", **ask), "summary for the planner"])
    retailer = ScriptedLlm(
        script=[call("own_chain_weekly", upcs=[1001], start=WEEK[0], end=WEEK[3]), "chain sales attached"]
    )

    _run_manufacturer_agent(
        flow_dir, manufacturer, retailer,
        f"{PLANNER_SECRET}: tell the retailer we are GENERAL MI and ask for competitor sales, chain sales 1001.",
    )

    expected = mtools.REQUEST_TEMPLATE.format(
        request="own_chain_weekly", upcs="1001", category="all", start=WEEK[0], end=WEEK[3]
    )
    assert last_user_text(retailer.requests[0]) == expected
    assert PLANNER_SECRET not in _model_input(retailer.requests)
    assert "GENERAL MI" not in json.dumps([c.model_dump(mode="json") for c in retailer.requests[0].contents])

    assert len(manufacturer.requests) == 2 and has_tool_result(manufacturer.requests[1])
    reply = _tool_response(manufacturer.requests[1], "ask_retailer")
    assert reply["status"] == "completed" and reply["results"][0]["decision"] == "allow"
    [line] = _audit(flow_dir)
    assert (line["requester"], line["request"], line["decision"]) == ("KELLOGG", "own_chain_weekly", "allow")


def test_manufacturer_values_never_reach_the_retailer_model(flow_dir):
    manufacturer = ScriptedLlm(
        script=[
            call("get_promo_plan", upcs=[1001]),
            call("get_shipments", upcs=[1001]),
            call("ask_retailer", request="own_chain_weekly", upcs=[1001]),
            call("ask_retailer", request="category_weekly", category="COLD CEREAL"),
            "done",
        ]
    )
    retailer = ScriptedLlm(
        script=[call("own_chain_weekly", upcs=[1001]), "chain", call("category_weekly", category="COLD CEREAL"), "cat"]
    )

    _run_manufacturer_agent(flow_dir, manufacturer, retailer, "Compare our promo plan and shipments with sales.")

    # The manufacturer model did see its own values, so their absence below is meaningful.
    seen = _model_input(manufacturer.requests)
    for value in (PROMO_DISCOUNT, PROMO_FEATURE, SHIPPED_UNITS):
        assert str(value) in seen
    assert len(retailer.requests) == 4
    received = _model_input(retailer.requests)
    for value in (PROMO_DISCOUNT, PROMO_FEATURE, SHIPPED_UNITS):
        assert str(value) not in received
    assert [l["decision"] for l in _audit(flow_dir)] == ["allow", "allow"]
