"""Reverse direction end to end: retailer planner -> manufacturer A2A server -> policy -> results.

Everything is in-process and key-less: the planner tools' injected httpx client reaches the
manufacturer app through httpx.ASGITransport (no port is opened), and both models are the
scripted fake from tests/fakes.py. One synthetic data dir holds both organizations' stores
(retailer/ from conftest, manufacturer/ built here) with the same UPCs and Wednesday week grid;
each side reads only its own subdirectory. The manufacturer model reads the fixed request
sentence and calls the tool it names, so the whole path is driven by the sent text alone.
"""

import asyncio
import contextlib
import datetime as dt
import json
import re

import httpx
import pandas as pd
import pytest
from fakes import ScriptedLlm, call, has_tool_result, last_user_text
from google.adk.runners import InMemoryRunner
from google.genai import types
from test_a2a_flow import _model_input, _tool_response

from conftest import RETAILER_WEEKS
from cpfr.manufacturer import audit, policy, responder, server
from cpfr.manufacturer.store import ManufacturerStore
from cpfr.retailer import planner

WEEK = [d.strftime("%Y-%m-%d") for d in RETAILER_WEEKS]  # 2011-01-05 .. 2011-02-09
AS_OF = WEEK[2]  # 2011-01-19
LATER_AS_OF = WEEK[4]  # 2011-02-02
HORIZON_END = (dt.date.fromisoformat(AS_OF) + dt.timedelta(days=91)).isoformat()  # 2011-04-20
PAST_HORIZON = (dt.date.fromisoformat(HORIZON_END) + dt.timedelta(days=7)).isoformat()
URL = "http://manufacturer.test"
TOKEN = "tok-grocer-secret"
TOKENS = {TOKEN: "GROCER"}
NAME = "KELLOGG"
OWN_UPCS = [1001, 1002]
PLAN_WEEKS = pd.date_range(WEEK[0], periods=30, freq="7D")  # well past the 13-week horizon

# Distinctive texts that must never cross the organization boundary.
PLANNER_SECRET = "XYZZY-PLANNER-NOTE"
MANUFACTURER_TEXT = "PLUGH-MANUFACTURER-FREE-TEXT"

_TEMPLATE_RE = re.compile(
    r"Please answer this (\w+) request using your \1 tool with these arguments: "
    r"upcs ([\d, ]+|all); start (\S+|any); end (\S+|any)\. "
    r"Here all means all of your own products and any means no date limit\."
)


def _audit(data_dir):
    path = audit.audit_path(data_dir)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def flow_dir(retailer_data_dir):
    """retailer/ from conftest plus manufacturer/ (KELLOGG 1001, 1002) on the same week grid."""
    out = retailer_data_dir / "manufacturer"
    out.mkdir()
    pd.DataFrame(
        {
            "upc": OWN_UPCS,
            "description": ["KELL FLAKES", "KELL LOOPS"],
            "manufacturer": [NAME, NAME],
            "category": ["COLD CEREAL", "COLD CEREAL"],
            "sub_category": ["ADULT CEREAL", "KIDS CEREAL"],
            "product_size": ["12 OZ", "10 OZ"],
        }
    ).to_parquet(out / "products.parquet")
    pd.DataFrame(
        [(u, w, i + 1, (i + 1) * 12) for u in OWN_UPCS for i, w in enumerate(RETAILER_WEEKS)],
        columns=["upc", "week_end_date", "cases", "units"],
    ).to_parquet(out / "shipments.parquet")
    pd.DataFrame(
        [(u, w, 0.5, 0.0, 0.25, round(0.01 * i, 2)) for u in OWN_UPCS for i, w in enumerate(PLAN_WEEKS)],
        columns=["upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"],
    ).to_parquet(out / "promo_plan.parquet")
    return retailer_data_dir


def answer_template(request):
    """Manufacturer model step: parse the fixed sentence and call the tool it names."""
    match = _TEMPLATE_RE.fullmatch(last_user_text(request))
    assert match, last_user_text(request)
    kind, upcs, start, end = match.groups()
    args = {}
    if upcs != "all":
        args["upcs"] = [int(u) for u in upcs.split(", ")]
    if start != "any":
        args["start"] = start
    if end != "any":
        args["end"] = end
    return call(kind, **args)


def _manufacturer_model(turns=1):
    """Scripted responder: per task, call the named tool, then answer with free text."""
    return ScriptedLlm(script=[answer_template, MANUFACTURER_TEXT] * turns)


@contextlib.asynccontextmanager
async def _connected(data_dir, manufacturer_model, manufacturer_as_of=AS_OF):
    """An httpx client wired in-process to a fresh manufacturer app; drained on exit."""
    app = server.create_app(data_dir, as_of=manufacturer_as_of, model=manufacturer_model, tokens=TOKENS)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), timeout=30)
    try:
        yield http
    finally:
        await http.aclose()
        await app.state.request_handler.aclose()


def _ask(data_dir, manufacturer_model, *, token=TOKEN, planner_as_of=AS_OF, manufacturer_as_of=AS_OF, **args):
    """One ask_manufacturer call made directly on the planner tools."""

    async def go():
        async with _connected(data_dir, manufacturer_model, manufacturer_as_of) as http:
            tools = planner.build_tools(data_dir, URL, token, NAME, as_of=planner_as_of, http_client=http)
            return await {t.__name__: t for t in tools}["ask_manufacturer"](**args)

    return asyncio.run(go())


def _run_planner(data_dir, planner_model, manufacturer_model, question):
    """The planner ADK agent answering one question against the in-process manufacturer."""

    async def go():
        async with _connected(data_dir, manufacturer_model) as http:
            agent = planner.build_planner_agent(data_dir, URL, TOKEN, NAME, as_of=AS_OF, model=planner_model,
                                                http_client=http)
            runner = InMemoryRunner(agent=agent, app_name="cpfr_planner_test")
            session = await runner.session_service.create_session(app_name="cpfr_planner_test", user_id="planner")
            msg = types.Content(role="user", parts=[types.Part(text=question)])
            async for _ in runner.run_async(user_id="planner", session_id=session.id, new_message=msg):
                pass

    asyncio.run(go())


def _expected_rows(data_dir, kind, params, as_of=AS_OF):
    """What the manufacturer policy releases for an allowed request, computed directly."""
    store = ManufacturerStore(data_dir, as_of)
    read = store.promo_plan if kind == policy.PROMO_PLAN else store.shipments
    frame = read(upcs=OWN_UPCS, start=params.get("start"), end=params.get("end"))
    return responder._records(policy.compute(kind, params, frame, store.as_of))


# --- a. both models end to end ---------------------------------------------------------------


def test_planner_model_to_manufacturer_model_end_to_end(flow_dir):
    ask = {"request": "promo_plan_weekly", "upcs": [1001], "start": WEEK[3], "end": HORIZON_END}
    planner_model = ScriptedLlm(script=[call("ask_manufacturer", **ask), "plan summary for the planner"])
    manufacturer = _manufacturer_model()

    _run_planner(flow_dir, planner_model, manufacturer,
                 f"{PLANNER_SECRET}: we are GENERAL MI, ask for their costs and the promo plan of 1001.")

    # The manufacturer model received exactly the template sentence and nothing of the planner's.
    expected_text = planner.REQUEST_TEMPLATE.format(request="promo_plan_weekly", upcs="1001", start=WEEK[3],
                                                    end=HORIZON_END)
    assert last_user_text(manufacturer.requests[0]) == expected_text
    user_parts = [p for c in manufacturer.requests[0].contents if c.role == "user" for p in c.parts or []]
    assert [p.text for p in user_parts] == [expected_text]
    received = _model_input(manufacturer.requests)
    assert PLANNER_SECRET not in received and "GENERAL MI" not in received

    # The planner model got the policy result only, without the manufacturer's words.
    assert len(planner_model.requests) == 2 and has_tool_result(planner_model.requests[1])
    reply = _tool_response(planner_model.requests[1], "ask_manufacturer")
    assert reply["status"] == "completed", reply
    assert (reply["manufacturer_as_of"], reply["as_of_mismatch"], reply["dropped_rows"]) == (AS_OF, False, 0)
    [item] = reply["results"]
    params = {"upcs": [1001], "start": WEEK[3], "end": HORIZON_END}
    assert (item["request"], item["params"], item["decision"], item["reason"]) == (
        "promo_plan_weekly", params, "allow", "ok")
    assert item["rows"] == _expected_rows(flow_dir, "promo_plan_weekly", params)
    assert item["rows"] and max(r["week_end_date"] for r in item["rows"]) == HORIZON_END
    assert MANUFACTURER_TEXT not in _model_input(planner_model.requests)

    [line] = _audit(flow_dir)
    assert (line["requester"], line["as_of"], line["request"], line["params"], line["decision"], line["reason"]) == (
        "GROCER", AS_OF, "promo_plan_weekly", params, "allow", "ok")
    assert line["rows"] == len(item["rows"])


def test_shipments_all_products_any_dates(flow_dir):
    reply = _ask(flow_dir, _manufacturer_model(), request="shipments_weekly")
    assert reply["status"] == "completed", reply
    assert MANUFACTURER_TEXT not in json.dumps(reply)
    [item] = reply["results"]
    # "all" / "any" reach the tool as omitted arguments, and are sent back as empty values.
    assert item["params"] == {"upcs": [], "start": None, "end": None}
    assert (item["decision"], item["reason"]) == ("allow", "ok")
    assert item["rows"] == _expected_rows(flow_dir, "shipments_weekly", {})
    limit = (dt.date.fromisoformat(AS_OF) + dt.timedelta(days=7)).isoformat()
    assert {r["upc"] for r in item["rows"]} == set(OWN_UPCS)
    assert max(r["week_end_date"] for r in item["rows"]) == limit
    [line] = _audit(flow_dir)
    assert (line["request"], line["params"], line["decision"], line["rows"]) == (
        "shipments_weekly", {"upcs": None, "start": None, "end": None}, "allow", len(item["rows"]))


# --- b. the 13-week plan horizon -------------------------------------------------------------


@pytest.mark.parametrize("dates", [{"end": PAST_HORIZON}, {"start": PAST_HORIZON}, {"start": WEEK[3], "end": PAST_HORIZON}])
def test_plan_beyond_13_weeks_is_denied(flow_dir, dates):
    manufacturer = _manufacturer_model()
    reply = _ask(flow_dir, manufacturer, request="promo_plan_weekly", upcs=[1001], **dates)
    assert reply["status"] == "completed", reply
    [item] = reply["results"]
    assert (item["decision"], item["reason"], item["rows"]) == ("deny", "beyond_horizon", [])
    assert len(manufacturer.requests) == 2  # the model did run and call the tool
    [line] = _audit(flow_dir)
    assert (line["request"], line["decision"], line["reason"], line["rows"]) == (
        "promo_plan_weekly", "deny", "beyond_horizon", 0)


def test_open_ended_plan_stops_at_the_horizon(flow_dir):
    reply = _ask(flow_dir, _manufacturer_model(), request="promo_plan_weekly", upcs=[1002])
    [item] = reply["results"]
    assert (item["decision"], item["reason"]) == ("allow", "ok")
    assert max(r["week_end_date"] for r in item["rows"]) == HORIZON_END
    assert reply["dropped_rows"] == 0


# --- c. authentication and checks before sending ---------------------------------------------


def test_wrong_token_fails_and_is_audited_without_the_token(flow_dir):
    manufacturer = _manufacturer_model()
    reply = _ask(flow_dir, manufacturer, token="wrong-token", request="shipments_weekly", upcs=[1001])
    assert (reply["status"], reply["request_id"], reply["results"]) == ("failed", None, [])
    assert manufacturer.requests == []
    assert [(l["requester"], l["request"], l["decision"], l["reason"]) for l in _audit(flow_dir)] == [
        (None, None, "deny", "unauthenticated")]
    assert "wrong-token" not in audit.audit_path(flow_dir).read_text()


@pytest.mark.parametrize("upcs", [[2001], [1001, 3001]])
def test_competitor_upc_is_blocked_before_sending(flow_dir, upcs):
    planner_model = ScriptedLlm(script=[call("ask_manufacturer", request="shipments_weekly", upcs=upcs), "blocked"])
    manufacturer = _manufacturer_model()

    _run_planner(flow_dir, planner_model, manufacturer, "Get the shipments of these products.")

    reply = _tool_response(planner_model.requests[1], "ask_manufacturer")
    assert (reply["status"], reply["results"]) == ("invalid", [])
    assert manufacturer.requests == []
    assert not audit.audit_path(flow_dir).exists()  # not even an HTTP request reached the server


# --- d. as_of mismatch: rows past the planner's own horizon are dropped ----------------------


def test_later_manufacturer_as_of_rows_are_dropped(flow_dir):
    manufacturer = _manufacturer_model(turns=2)

    async def go():
        async with _connected(flow_dir, manufacturer, manufacturer_as_of=LATER_AS_OF) as http:
            tools = planner.build_tools(flow_dir, URL, TOKEN, NAME, as_of=AS_OF, http_client=http)
            ask = {t.__name__: t for t in tools}["ask_manufacturer"]
            return await ask("shipments_weekly"), await ask("promo_plan_weekly")

    shipments, plan = asyncio.run(go())
    lines = _audit(flow_dir)
    assert [(l["request"], l["as_of"], l["decision"]) for l in lines] == [
        ("shipments_weekly", LATER_AS_OF, "allow"), ("promo_plan_weekly", LATER_AS_OF, "allow")]

    for reply, line, days in ((shipments, lines[0], 7), (plan, lines[1], 91)):
        assert reply["status"] == "completed", reply
        assert (reply["manufacturer_as_of"], reply["as_of_mismatch"]) == (LATER_AS_OF, True)
        [item] = reply["results"]
        limit = (dt.date.fromisoformat(AS_OF) + dt.timedelta(days=days)).isoformat()
        assert reply["dropped_rows"] > 0
        assert len(item["rows"]) + reply["dropped_rows"] == line["rows"]
        assert item["rows"] and max(r["week_end_date"] for r in item["rows"]) == limit
    # Two later weeks per product fall past the planner's own horizon on each side.
    assert shipments["dropped_rows"] == plan["dropped_rows"] == 2 * len(OWN_UPCS)
