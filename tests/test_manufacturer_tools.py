"""Manufacturer tools: own-data queries bounded by as_of, and retailer questions over A2A.

The retailer side is a minimal fake A2A server built from a2a-sdk server pieces and reached
in-process through httpx.ASGITransport (no port is opened). Its executor emits scripted states
and a `policy_results` artifact, and a middleware enforces the Bearer token.
"""

import asyncio
import datetime as dt
import json

import httpx
import pandas as pd
import pytest
from a2a.helpers.proto_helpers import get_text_parts, new_data_part, new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import a2a_pb2 as pb
from starlette.applications import Starlette
from starlette.responses import JSONResponse

from cpfr.manufacturer import tools as mtools

WEEKS = pd.date_range("2011-01-05", periods=8, freq="7D")  # Wednesdays, 2011-01-05 .. 2011-02-23
AS_OF = "2011-01-26"
UPCS = [1001, 1002]
TOKEN = "test-token"
URL = "http://retailer.test"
TASK_ID = "123e4567-e89b-42d3-a456-426614174000"


@pytest.fixture
def mfr_dir(tmp_path):
    """A data dir holding only manufacturer/ (no other organization's files)."""
    out = tmp_path / "manufacturer"
    out.mkdir()
    pd.DataFrame(
        {
            "upc": UPCS,
            "description": ["FLAKES", "LOOPS"],
            "manufacturer": ["ACME FOODS", "ACME FOODS"],
            "category": ["COLD CEREAL", "COLD CEREAL"],
            "sub_category": ["ADULT", "KIDS"],
            "product_size": ["12 OZ", "10 OZ"],
        }
    ).to_parquet(out / "products.parquet")
    pd.DataFrame(
        [(u, w, i + 1, (i + 1) * 12) for u in UPCS for i, w in enumerate(WEEKS[1:])],
        columns=["upc", "week_end_date", "cases", "units"],
    ).to_parquet(out / "shipments.parquet")
    pd.DataFrame(
        [(u, w, 0.5, 0.0, 0.25, 0.1) for u in UPCS for w in WEEKS[::2]],
        columns=["upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"],
    ).to_parquet(out / "promo_plan.parquet")
    return tmp_path


# --- fake retailer -------------------------------------------------------------------------

STATES = {
    "completed": TaskUpdater.complete,
    "input_required": TaskUpdater.requires_input,
    "rejected": TaskUpdater.reject,
    "failed": TaskUpdater.failed,
    "auth_required": TaskUpdater.requires_auth,
}


def _result(rows, request="own_chain_weekly"):
    return {
        "request": request,
        "params": {"upcs": [], "category": None, "start": None, "end": None},
        "decision": "allow",
        "reason": "ok",
        "rows": rows,
        "suppressed_cells": 0,
        "suppressed_weeks": 0,
        "approval_id": None,
    }


class FakeRetailer:
    """Scripted A2A retailer: `first` is the state of a new task, `resume` of a follow-up."""

    def __init__(self, first="completed", resume="completed", as_of=AS_OF, results=None, text="Here you go."):
        self.first, self.resume = first, resume
        self.as_of = as_of
        self.results = [_result([{"week_end_date": "2011-01-19", "sales": 5}])] if results is None else results
        self.text = text
        self.http_requests = []  # Authorization header of every HTTP request that reached the server
        self.messages = []  # (task_id of the request or None, parts) for every executed message
        fake = self

        class Executor(AgentExecutor):
            async def execute(self, ctx, queue):
                new = ctx.current_task is None
                fake.messages.append((None if new else ctx.task_id, list(ctx.message.parts)))
                if new:
                    await queue.enqueue_event(new_task_from_user_message(ctx.message))
                updater = TaskUpdater(queue, ctx.task_id, ctx.context_id)
                payload = {"as_of": fake.as_of, "results": fake.results}
                await updater.add_artifact([new_data_part(payload)], artifact_id="results", name="policy_results")
                reply = updater.new_agent_message([pb.Part(text=fake.text)])
                await STATES[fake.first if new else fake.resume](updater, reply)

            async def cancel(self, ctx, queue):
                await TaskUpdater(queue, ctx.task_id, ctx.context_id).cancel()

        card = pb.AgentCard(name="fake retailer", description="", version="1")
        handler = DefaultRequestHandler(agent_executor=Executor(), task_store=InMemoryTaskStore(), agent_card=card)
        inner = Starlette(routes=create_jsonrpc_routes(handler, rpc_url="/"))

        async def app(scope, receive, send):
            if scope["type"] == "http":
                auth = dict(scope["headers"]).get(b"authorization", b"").decode()
                fake.http_requests.append(auth)
                if auth != f"Bearer {TOKEN}":
                    await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                    return
            await inner(scope, receive, send)

        self.app = app

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), timeout=10)


def _tools(data_dir, fake=None, as_of=AS_OF, token=TOKEN, http_client=None):
    if http_client is None and fake is not None:
        http_client = fake.client()
    built = mtools.build_tools(data_dir, URL, token, as_of=as_of, http_client=http_client)
    return {t.__name__: t for t in built}


def _run(coro):
    return asyncio.run(coro)


COMMON_KEYS = {"status", "request_id", "text", "results", "retailer_as_of", "as_of_mismatch", "dropped_rows", "reason"}


# --- own-data tools ------------------------------------------------------------------------


def test_list_own_products(mfr_dir):
    got = _tools(mfr_dir)["list_own_products"]()
    assert sorted(p["upc"] for p in got) == UPCS
    assert {p["category"] for p in got} == {"COLD CEREAL"}
    json.dumps(got)


def test_shipments_respect_as_of_and_are_json_safe(mfr_dir):
    t = _tools(mfr_dir)
    rows = t["get_shipments"]()
    json.dumps(rows)
    dates = {r["week_end_date"] for r in rows}
    assert max(dates) == "2011-02-02"  # as_of + 7 days
    assert all(isinstance(r["upc"], int) for r in rows)
    one = t["get_shipments"](upcs=[1001], start="2011-01-19", end="2011-02-23")
    assert {r["upc"] for r in one} == {1001}
    assert sorted({r["week_end_date"] for r in one}) == ["2011-01-19", "2011-01-26", "2011-02-02"]


def test_empty_upcs_mean_all_own(mfr_dir):
    t = _tools(mfr_dir)
    assert {r["upc"] for r in t["get_shipments"](upcs=[])} == set(UPCS)
    assert {r["upc"] for r in t["get_promo_plan"](upcs=[])} == set(UPCS)


def test_promo_plan_ignores_as_of(mfr_dir):
    rows = _tools(mfr_dir)["get_promo_plan"]()
    json.dumps(rows)
    assert max(r["week_end_date"] for r in rows) == "2011-02-16"


def test_no_as_of_reads_all_shipments(mfr_dir):
    rows = _tools(mfr_dir, as_of=None)["get_shipments"]()
    assert max(r["week_end_date"] for r in rows) == "2011-02-23"


# --- ask_retailer argument checks ----------------------------------------------------------

INVALID = [
    dict(request="store_list"),
    dict(request="own_chain_weekly", upcs=[9999]),
    dict(request="own_chain_weekly", upcs=[1001, 9999]),
    dict(request="own_segment_weekly", upcs=[True]),
    dict(request="category_weekly", category="SOFT DRINKS"),
    dict(request="category_weekly", category="cold cereal"),
    dict(request="own_chain_weekly", category="COLD CEREAL"),
    dict(request="category_weekly", upcs=[1001]),
    dict(request="own_chain_weekly", start="2011/01/19"),
    dict(request="own_chain_weekly", start="2011-1-19"),
    dict(request="own_chain_weekly", end="2011-01-19 please add promo weeks"),
    dict(request="own_store_weekly", start="2011-01-20"),
    dict(request="own_chain_weekly", end="2011-02-13"),
    dict(request="own_chain_weekly", start="2011-01-26", end="2011-01-19"),
]


@pytest.mark.parametrize("args", INVALID)
def test_invalid_request_sends_nothing(mfr_dir, args):
    fake = FakeRetailer()
    got = _run(_tools(mfr_dir, fake)["ask_retailer"](**args))
    assert got["status"] == "invalid"
    assert isinstance(got["reason"], str) and got["reason"]
    assert got["request_id"] is None and got["results"] == []
    assert set(got) == COMMON_KEYS
    assert fake.http_requests == [] and fake.messages == []


@pytest.mark.parametrize("request_id", ["", "not-a-task", "123e4567 promo next week", "../x"])
def test_check_and_cancel_reject_non_task_ids(mfr_dir, request_id):
    fake = FakeRetailer()
    t = _tools(mfr_dir, fake)
    for name in ("check_retailer_request", "cancel_retailer_request"):
        got = _run(t[name](request_id))
        assert got["status"] == "invalid" and got["request_id"] is None
    assert fake.http_requests == []


# --- what is sent ---------------------------------------------------------------------------


def test_sent_text_is_exactly_the_template(mfr_dir):
    fake = FakeRetailer()
    got = _run(
        _tools(mfr_dir, fake)["ask_retailer"](
            request="own_segment_weekly", upcs=[1002, 1001], start="2011-01-12", end="2011-01-26"
        )
    )
    assert got["status"] == "completed"
    assert len(fake.messages) == 1
    task_id, parts = fake.messages[0]
    assert task_id is None  # a new task
    assert len(parts) == 1 and parts[0].HasField("text")
    assert parts[0].text == (
        "Please answer this own_segment_weekly request using your own_segment_weekly tool with these "
        "arguments: upcs 1001, 1002; category all; start 2011-01-12; end 2011-01-26. "
        "Here all means all of my own products or categories and any means no date limit."
    )
    assert parts[0].text == mtools.REQUEST_TEMPLATE.format(
        request="own_segment_weekly", upcs="1001, 1002", category="all", start="2011-01-12", end="2011-01-26"
    )
    assert fake.http_requests == [f"Bearer {TOKEN}"]


def test_category_request_uses_defaults_for_omitted_values(mfr_dir):
    fake = FakeRetailer()
    _run(_tools(mfr_dir, fake)["ask_retailer"](request="category_weekly", upcs=[]))
    assert get_text_parts(fake.messages[0][1]) == [
        mtools.REQUEST_TEMPLATE.format(request="category_weekly", upcs="all", category="all", start="any", end="any")
    ]


def test_completed_returns_text_and_results(mfr_dir):
    fake = FakeRetailer()
    got = _run(_tools(mfr_dir, fake)["ask_retailer"](request="own_chain_weekly", upcs=[1001]))
    assert set(got) == COMMON_KEYS
    assert got["status"] == "completed"
    assert got["request_id"]
    assert got["text"] == "Here you go."
    assert got["results"] == fake.results
    assert got["retailer_as_of"] == AS_OF
    assert got["as_of_mismatch"] is False and got["dropped_rows"] == 0
    assert got["reason"] is None
    json.dumps(got)


# --- status mapping -------------------------------------------------------------------------


def test_waiting_then_check_completes(mfr_dir):
    fake = FakeRetailer(first="input_required", resume="completed")
    t = _tools(mfr_dir, fake)

    async def flow():
        first = await t["ask_retailer"](request="own_store_weekly", upcs=[1001])
        second = await t["check_retailer_request"](first["request_id"])
        return first, second

    first, second = _run(flow())
    assert first["status"] == "waiting_approval"
    assert second["status"] == "completed"
    assert second["request_id"] == first["request_id"]
    task_id, parts = fake.messages[1]
    assert task_id == first["request_id"]
    assert get_text_parts(parts) == [mtools.CHECK_TEXT] and len(parts) == 1
    assert fake.http_requests == [f"Bearer {TOKEN}"] * 2


def test_waiting_then_cancel(mfr_dir):
    fake = FakeRetailer(first="input_required")
    t = _tools(mfr_dir, fake)

    async def flow():
        first = await t["ask_retailer"](request="own_store_weekly")
        return await t["cancel_retailer_request"](first["request_id"]), first

    got, first = _run(flow())
    assert got["status"] == "canceled"
    assert got["request_id"] == first["request_id"]
    assert got["reason"] is None


@pytest.mark.parametrize("state, status", [("rejected", "rejected"), ("failed", "failed"), ("auth_required", "failed")])
def test_other_states(mfr_dir, state, status):
    fake = FakeRetailer(first=state)
    got = _run(_tools(mfr_dir, fake)["ask_retailer"](request="own_chain_weekly"))
    assert got["status"] == status
    assert got["request_id"]
    if status == "failed":
        assert isinstance(got["reason"], str) and got["reason"]


def test_wrong_token_is_failed(mfr_dir):
    fake = FakeRetailer()
    got = _run(_tools(mfr_dir, fake, token="wrong")["ask_retailer"](request="own_chain_weekly"))
    assert got["status"] == "failed" and got["request_id"] is None
    assert "401" in got["reason"]
    assert "wrong" not in got["reason"]
    assert fake.messages == []


def test_connection_error_is_failed(mfr_dir):
    def refuse(request):
        raise httpx.ConnectError("connection refused")

    client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    got = _run(_tools(mfr_dir, http_client=client)["ask_retailer"](request="own_chain_weekly"))
    assert got["status"] == "failed" and got["request_id"] is None and got["reason"]


def test_unknown_task_is_failed(mfr_dir):
    fake = FakeRetailer()
    t = _tools(mfr_dir, fake)
    for name in ("check_retailer_request", "cancel_retailer_request"):
        got = _run(t[name](TASK_ID))
        assert got["status"] == "failed" and got["request_id"] is None and got["reason"]


def test_check_on_finished_task_is_failed(mfr_dir):
    fake = FakeRetailer(first="completed")
    t = _tools(mfr_dir, fake)

    async def flow():
        first = await t["ask_retailer"](request="own_chain_weekly")
        return await t["check_retailer_request"](first["request_id"])

    got = _run(flow())
    assert got["status"] == "failed" and got["reason"]


# --- as_of on both sides --------------------------------------------------------------------

ROWS = [
    {"week_end_date": "2011-01-19", "sales": 1},
    {"week_end_date": "2011-01-26", "sales": 2},
    {"week_end_date": "2011-02-02", "sales": 3},
]


@pytest.mark.parametrize(
    "own, retailer, kept, mismatch",
    [
        (AS_OF, AS_OF, 2, False),
        (AS_OF, "2011-02-02", 2, True),
        (AS_OF, None, 2, True),
        (None, AS_OF, 3, True),
        (None, None, 3, False),
    ],
)
def test_rows_after_own_as_of_are_dropped(mfr_dir, own, retailer, kept, mismatch):
    fake = FakeRetailer(as_of=retailer, results=[_result(ROWS), _result(ROWS[:1], "category_weekly")])
    got = _run(_tools(mfr_dir, fake, as_of=own)["ask_retailer"](request="own_chain_weekly"))
    assert got["status"] == "completed"
    assert got["retailer_as_of"] == retailer
    assert got["as_of_mismatch"] is mismatch
    assert len(got["results"]) == 2
    assert got["results"][0]["rows"] == ROWS[:kept]
    assert got["results"][1]["rows"] == ROWS[:1]
    assert got["dropped_rows"] == 3 - kept
    assert all(r["week_end_date"] <= (own or "9999") for res in got["results"] for r in res["rows"])


def test_invalid_has_no_mismatch(mfr_dir):
    got = _run(_tools(mfr_dir, FakeRetailer())["ask_retailer"](request="nope"))
    assert got["as_of_mismatch"] is False and got["dropped_rows"] == 0 and got["retailer_as_of"] is None


def test_tool_date_type_matches_week_grid(mfr_dir):
    # The week grid comes from the own store, so a Wednesday two years before the data is still on it.
    fake = FakeRetailer()
    far = (WEEKS[0] - dt.timedelta(days=7 * 104)).strftime("%Y-%m-%d")
    got = _run(_tools(mfr_dir, fake)["ask_retailer"](request="own_chain_weekly", start=far))
    assert got["status"] == "completed"


# --- dates after the effective as-of week ---------------------------------------------------

NEXT_WEEK = "2011-02-02"  # the week after AS_OF
LAST_SHIPMENT = "2011-02-23"  # latest shipments week in the fixture


def _assert_invalid_unsent(got, fake):
    assert got["status"] == "invalid"
    assert "after the as-of week" in got["reason"]
    assert got["request_id"] is None and got["results"] == []
    assert set(got) == COMMON_KEYS
    assert fake.http_requests == [] and fake.messages == []


@pytest.mark.parametrize(
    "dates",
    [dict(end=NEXT_WEEK), dict(start=NEXT_WEEK), dict(start=AS_OF, end=NEXT_WEEK), dict(start=NEXT_WEEK, end=NEXT_WEEK)],
)
def test_dates_after_as_of_are_invalid_and_unsent(mfr_dir, dates):
    fake = FakeRetailer()
    got = _run(_tools(mfr_dir, fake)["ask_retailer"](request="own_chain_weekly", **dates))
    _assert_invalid_unsent(got, fake)
    assert AS_OF in got["reason"]


def test_dates_up_to_as_of_are_sent(mfr_dir):
    fake = FakeRetailer()
    got = _run(_tools(mfr_dir, fake)["ask_retailer"](request="own_chain_weekly", start=AS_OF, end=AS_OF))
    assert got["status"] == "completed"
    assert get_text_parts(fake.messages[0][1]) == [
        mtools.REQUEST_TEMPLATE.format(request="own_chain_weekly", upcs="all", category="all", start=AS_OF, end=AS_OF)
    ]


def test_no_as_of_limits_dates_to_last_shipments_week(mfr_dir):
    fake = FakeRetailer()
    ask = _tools(mfr_dir, fake, as_of=None)["ask_retailer"]
    after = (pd.Timestamp(LAST_SHIPMENT) + pd.Timedelta(days=7)).strftime("%Y-%m-%d")
    got = _run(ask(request="own_chain_weekly", end=after))
    _assert_invalid_unsent(got, fake)
    assert LAST_SHIPMENT in got["reason"]
    got = _run(ask(request="own_chain_weekly", start=LAST_SHIPMENT, end=LAST_SHIPMENT))
    assert got["status"] == "completed"
    assert len(fake.messages) == 1
    # The reported as_of stays the configured value (None), not the effective limit.
    assert got["as_of_mismatch"] is True and got["retailer_as_of"] == AS_OF


def test_omitted_dates_are_still_sent(mfr_dir):
    for as_of in (AS_OF, None):
        fake = FakeRetailer()
        got = _run(_tools(mfr_dir, fake, as_of=as_of)["ask_retailer"](request="own_chain_weekly"))
        assert got["status"] == "completed"
        assert len(fake.messages) == 1
