"""The manufacturer responder: policy-gated tools and the agent that answers the retailer."""

import asyncio
import contextvars
import datetime as dt
import inspect
import json
import math

import numpy as np
import pandas as pd
import pytest
from google.adk.agents import LlmAgent

from cpfr.manufacturer import audit, responder
from cpfr.manufacturer import forecast as fc
from cpfr.manufacturer.store import ManufacturerStore
from fakes import ScriptedLlm, call

TOOL_NAMES = ["list_own_products", "promo_plan_weekly", "shipments_weekly", "forecast_weekly"]
AS_OF = "2011-01-26"
FIRST = dt.date(2011, 1, 5)
SHIP_WEEKS = [FIRST + dt.timedelta(days=7 * i) for i in range(7)]  # last 2011-02-16
PLAN_WEEKS = [FIRST + dt.timedelta(days=7 * i) for i in range(30)]
PROMO_KEYS = ["upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"]
SHIP_KEYS = ["upc", "week_end_date", "cases", "units"]
FORECAST_KEYS = ["upc", "week_end_date", "forecast_units", "baseline_units", "lift", "promo_planned"]
AUDIT_FIELDS = {"ts", "requester", "as_of", "request", "params", "decision", "reason", "rows"}


@pytest.fixture(autouse=True)
def current_model(monkeypatch):
    """The hand-computed forecast numbers below assume the switch constants of decision 0009."""
    monkeypatch.setattr(fc, "LIFT_BASE", "current")
    monkeypatch.setattr(fc, "POST_PROMO", False)
    monkeypatch.setattr(fc, "LEVEL_WEIGHT", 0.0)
    monkeypatch.setattr(fc, "LIFT_KINDS", "two")
    monkeypatch.setattr(fc, "LIFT_MODEL", "kinds")


@pytest.fixture
def data_dir(tmp_path):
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
    pd.DataFrame(
        [(u, pd.Timestamp(w), i + 1, (i + 1) * 12) for u in (1001, 1002) for i, w in enumerate(SHIP_WEEKS)],
        columns=SHIP_KEYS,
    ).to_parquet(out / "shipments.parquet")
    pd.DataFrame(
        [
            (u, pd.Timestamp(w), 0.5, 0.0, 0.25, np.nan if i == 0 else 0.1)
            for u in (1001, 1002)
            for i, w in enumerate(PLAN_WEEKS)
        ],
        columns=PROMO_KEYS,
    ).to_parquet(out / "promo_plan.parquet")
    return tmp_path


def _tools(data_dir, as_of=AS_OF, requester="GROCER"):
    return {t.__name__: t for t in responder.build_responder_tools(requester, data_dir, as_of)}


def _audit_lines(data_dir):
    path = audit.audit_path(data_dir)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def no_rows_read(monkeypatch):
    """Make any plan or shipment query fail loudly."""

    def fail(*args, **kwargs):
        raise AssertionError("plan/shipments must not be queried")

    monkeypatch.setattr(ManufacturerStore, "promo_plan", fail)
    monkeypatch.setattr(ManufacturerStore, "shipments", fail)


# --- tool set -----------------------------------------------------------------


def test_exactly_four_tools_in_order_without_bound_params(data_dir):
    tools = responder.build_responder_tools("GROCER", data_dir, AS_OF)
    assert [t.__name__ for t in tools] == TOOL_NAMES
    for t in tools:
        assert not set(inspect.signature(t).parameters) & {"requester", "as_of", "data_dir"}


def test_adk_can_declare_every_tool(data_dir):
    from google.adk.tools import FunctionTool

    for f in responder.build_responder_tools("GROCER", data_dir, AS_OF):
        decl = FunctionTool(f)._get_declaration()
        assert decl.name == f.__name__
        schema = decl.parameters_json_schema or {"properties": {}}
        assert set(schema["properties"]) == set(inspect.signature(f).parameters)


def test_product_list_is_not_audited(data_dir):
    rows = _tools(data_dir)["list_own_products"]()
    assert [r["upc"] for r in rows] == [1001, 1002]
    assert all(type(r["upc"]) is int for r in rows)
    assert _audit_lines(data_dir) == []


# --- decide -> query -> audit -> return ------------------------------------------


@pytest.mark.parametrize(
    "tool,kwargs,reason",
    [
        ("promo_plan_weekly", {"upcs": [9999]}, "not_own_product"),
        ("shipments_weekly", {"upcs": [1001, 9999]}, "not_own_product"),
        ("promo_plan_weekly", {"start": "2011/01/05"}, "invalid_request"),
        ("shipments_weekly", {"start": "2011-02-02", "end": "2011-01-05"}, "invalid_request"),
        ("promo_plan_weekly", {"end": "2011-05-04"}, "beyond_horizon"),
        ("forecast_weekly", {"upcs": [1001, 9999]}, "not_own_product"),
        ("forecast_weekly", {"end": "2011-05-04"}, "beyond_horizon"),
        ("forecast_weekly", {"start": "bad"}, "invalid_request"),
    ],
)
def test_deny_returns_no_rows_and_never_queries(data_dir, no_rows_read, tool, kwargs, reason):
    out = _tools(data_dir)[tool](**kwargs)
    assert out == {"decision": "deny", "reason": reason, "rows": []}
    [line] = _audit_lines(data_dir)
    assert (line["decision"], line["reason"], line["rows"]) == ("deny", reason, 0)


def test_promo_allow_rows_contract_and_audit(data_dir):
    out = _tools(data_dir)["promo_plan_weekly"](upcs=[1001], start="2011-01-05", end="2011-01-19")
    assert set(out) == {"decision", "reason", "rows"}
    assert (out["decision"], out["reason"]) == ("allow", "ok")
    rows = out["rows"]
    assert [r["week_end_date"] for r in rows] == ["2011-01-05", "2011-01-12", "2011-01-19"]
    assert all(list(r) == PROMO_KEYS for r in rows)
    assert rows[0]["avg_discount"] is None  # NaN -> null
    assert type(rows[0]["upc"]) is int and type(rows[1]["avg_discount"]) is float
    json.dumps(out, allow_nan=False)
    [line] = _audit_lines(data_dir)
    assert set(line) == AUDIT_FIELDS
    assert line["requester"] == "GROCER" and line["as_of"] == AS_OF
    assert line["request"] == "promo_plan_weekly"
    assert line["params"] == {"upcs": [1001], "start": "2011-01-05", "end": "2011-01-19"}
    assert (line["decision"], line["reason"], line["rows"]) == ("allow", "ok", 3)


def test_shipments_rows_are_ints_and_sorted(data_dir):
    rows = _tools(data_dir)["shipments_weekly"]()["rows"]
    assert all(list(r) == SHIP_KEYS for r in rows)
    assert all(type(r[k]) is int for r in rows for k in ("upc", "cases", "units"))
    assert [(r["upc"], r["week_end_date"]) for r in rows] == sorted((r["upc"], r["week_end_date"]) for r in rows)
    json.dumps(rows, allow_nan=False)


def test_audit_params_are_args_as_received(data_dir):
    _tools(data_dir)["shipments_weekly"](upcs=["1001"])
    [line] = _audit_lines(data_dir)
    assert line["params"] == {"upcs": ["1001"], "start": None, "end": None}


def test_promo_end_omitted_runs_to_horizon_end(data_dir):
    rows = _tools(data_dir)["promo_plan_weekly"](upcs=[1001])["rows"]
    assert max(r["week_end_date"] for r in rows) == "2011-04-27"  # AS_OF + 91 days


def test_shipments_stop_at_as_of_plus_one_week(data_dir):
    rows = _tools(data_dir)["shipments_weekly"](end="2011-02-16")["rows"]
    assert max(r["week_end_date"] for r in rows) == "2011-02-02"


def test_as_of_none_uses_last_shipment_week_and_audits_null(data_dir):
    tools = _tools(data_dir, as_of=None)
    rows = tools["promo_plan_weekly"](upcs=[1001])["rows"]
    assert max(r["week_end_date"] for r in rows) == "2011-05-18"  # 2011-02-16 + 91 days
    assert tools["promo_plan_weekly"](start="2011-05-25")["reason"] == "beyond_horizon"
    assert max(r["week_end_date"] for r in tools["shipments_weekly"]()["rows"]) == "2011-02-16"
    assert {line["as_of"] for line in _audit_lines(data_dir)} == {None}


def test_one_audit_line_per_request_call_with_same_fields(data_dir):
    tools = _tools(data_dir)
    tools["promo_plan_weekly"]()
    tools["shipments_weekly"](upcs=[9999])
    tools["list_own_products"]()
    lines = _audit_lines(data_dir)
    assert [line["decision"] for line in lines] == ["allow", "deny"]
    assert all(set(line) == AUDIT_FIELDS for line in lines)


# --- forecast_weekly ---------------------------------------------------------------------
# Fixture at as-of 2011-01-26: shipments up to 2011-02-02 are the sales proxies of 2010-12-29 (12,
# no plan row), 2011-01-05..01-26 (24, 36, 48, 60, all plan weeks at share 0.5 = promotion).
# Baseline 12, lift median(2, 3, 4, 5) = 3.5, every forecast week is planned -> 42.


def test_forecast_allow_rows_contract_values_and_audit(data_dir):
    out = _tools(data_dir)["forecast_weekly"](upcs=[1001])
    assert set(out) == {"decision", "reason", "rows"}
    assert (out["decision"], out["reason"]) == ("allow", "ok")
    rows = out["rows"]
    assert all(list(r) == FORECAST_KEYS for r in rows)
    expected_weeks = [(dt.date(2011, 1, 26) + dt.timedelta(days=7 * k)).isoformat() for k in range(1, 14)]
    assert [r["week_end_date"] for r in rows] == expected_weeks  # ends at the horizon end 2011-04-27
    assert all(type(r["upc"]) is int and type(r["promo_planned"]) is bool for r in rows)
    assert all(type(r[k]) is float for r in rows for k in ("forecast_units", "baseline_units", "lift"))
    assert {(r["baseline_units"], r["lift"], r["forecast_units"], r["promo_planned"]) for r in rows} == {
        (12.0, 3.5, 42.0, True)
    }
    json.dumps(out, allow_nan=False)
    [line] = _audit_lines(data_dir)
    assert set(line) == AUDIT_FIELDS
    assert line["request"] == "forecast_weekly"
    assert line["params"] == {"upcs": [1001], "start": None, "end": None}
    assert (line["decision"], line["reason"], line["rows"]) == ("allow", "ok", 13)


def test_forecast_rows_of_a_upc_do_not_depend_on_the_other_requested_upcs(tmp_path, monkeypatch):
    # 1001: plain 8 over the 13-week window, strong 40 at 2010-12-15, then 12 (post-promotion ratio 1.5).
    # 1002: flat 20, no promotion history, strong in the first forecast week. With POST_PROMO its
    # second forecast week falls back to the post-promotion ratio pooled over all own UPCs (1.5).
    monkeypatch.setattr(fc, "POST_PROMO", True)
    as_of = dt.date(2011, 1, 26)
    week = dt.timedelta(days=7)
    sales = {1001: {as_of - k * week: 8 for k in range(13)} | {as_of - 6 * week: 40, as_of - 5 * week: 12},
             1002: {as_of - k * week: 20 for k in range(13)}}
    out = tmp_path / "manufacturer"
    out.mkdir()
    pd.DataFrame(
        {"upc": [1001, 1002], "description": ["FLAKES", "LOOPS"], "manufacturer": ["ACME FOODS"] * 2,
         "category": ["COLD CEREAL"] * 2, "sub_category": ["ADULT", "KIDS"], "product_size": ["12 OZ", "10 OZ"]}
    ).to_parquet(out / "products.parquet")
    pd.DataFrame(
        [(u, pd.Timestamp(s + week), 1, units) for u, weeks in sales.items() for s, units in weeks.items()],
        columns=SHIP_KEYS,
    ).to_parquet(out / "shipments.parquet")
    pd.DataFrame(
        [(1001, pd.Timestamp(as_of - 6 * week), 1.0, 0.0, 0.0, 0.2), (1002, pd.Timestamp(as_of + week), 1.0, 0.0, 0.0, 0.2)],
        columns=PROMO_KEYS,
    ).to_parquet(out / "promo_plan.parquet")
    tools = _tools(tmp_path, as_of=as_of.isoformat())
    alone = tools["forecast_weekly"](upcs=[1002])["rows"]
    together = [r for r in tools["forecast_weekly"]()["rows"] if r["upc"] == 1002]
    assert alone == together
    assert (alone[1]["lift"], alone[1]["forecast_units"], alone[1]["promo_planned"]) == (1.5, 30.0, False)


def test_forecast_all_own_products_sorted(data_dir):
    rows = _tools(data_dir)["forecast_weekly"]()["rows"]
    assert len(rows) == 26
    keys = [(r["upc"], r["week_end_date"]) for r in rows]
    assert keys == sorted(keys) and {r["upc"] for r in rows} == {1001, 1002}


def test_forecast_end_exactly_horizon_end_allowed(data_dir):
    out = _tools(data_dir)["forecast_weekly"](start="2011-04-27", end="2011-04-27")
    assert out["decision"] == "allow" and len(out["rows"]) == 2


def test_forecast_past_period_is_empty_allow(data_dir):
    out = _tools(data_dir)["forecast_weekly"](start="2011-01-05", end="2011-01-26")
    assert (out["decision"], out["rows"]) == ("allow", [])


def test_forecast_cells_do_not_depend_on_request_period(data_dir):
    tools = _tools(data_dir)
    full = {(r["upc"], r["week_end_date"]): r for r in tools["forecast_weekly"]()["rows"]}
    part = tools["forecast_weekly"](upcs=["1002"], start="2011-03-02", end="2011-03-16")["rows"]
    assert [r["week_end_date"] for r in part] == ["2011-03-02", "2011-03-09", "2011-03-16"]
    assert all(r == full[(r["upc"], r["week_end_date"])] for r in part)


def test_forecast_store_reads_ignore_request_period(data_dir, monkeypatch):
    calls = []
    for name in ("promo_plan", "shipments"):
        original = getattr(ManufacturerStore, name)

        def spy(self, *args, _name=name, _original=original, **kwargs):
            calls.append((_name, args, kwargs))
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(ManufacturerStore, name, spy)
    _tools(data_dir)["forecast_weekly"](upcs=["1001"], start="2011-03-02", end="2011-03-16")
    assert {c[0] for c in calls} == {"promo_plan", "shipments"}
    for _, args, kwargs in calls:
        # Every own UPC, not only the requested one: the forecast pools post-promotion weeks over its input.
        assert not args and set(kwargs) == {"upcs"} and list(kwargs["upcs"]) == [1001, 1002]


def test_forecast_as_of_none_uses_last_shipment_week(data_dir):
    rows = _tools(data_dir, as_of=None)["forecast_weekly"](upcs=[1001])["rows"]
    assert rows[0]["week_end_date"] == "2011-02-23" and rows[-1]["week_end_date"] == "2011-05-18"


# --- audit failure ------------------------------------------------------------------


def test_audit_failure_raises_and_returns_nothing(data_dir):
    audit.audit_path(data_dir).mkdir()  # appending to a directory fails
    tools = _tools(data_dir)
    with pytest.raises(OSError):
        tools["promo_plan_weekly"]()
    with pytest.raises(OSError):
        tools["shipments_weekly"](upcs=[9999])
    with pytest.raises(OSError):
        tools["forecast_weekly"]()


def test_missing_manufacturer_dir_raises(tmp_path):
    tools = _tools(tmp_path)
    with pytest.raises(Exception):
        tools["shipments_weekly"]()
    assert not (tmp_path / "manufacturer").exists()


def test_audit_record_failure_propagates_and_collects_nothing(data_dir, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(audit, "record", broken)
    with responder.task_results() as results:
        with pytest.raises(RuntimeError):
            _tools(data_dir)["promo_plan_weekly"]()
    assert results == []


# --- per-task result collection -----------------------------------------------------


def test_task_results_collects_requests_but_not_product_list(data_dir):
    tools = _tools(data_dir)
    with responder.task_results() as results:
        tools["list_own_products"]()
        allowed = tools["shipments_weekly"](upcs=[1001], end="2011-01-12")
        tools["promo_plan_weekly"](upcs=[9999])
    assert results == [
        {"request": "shipments_weekly", "params": {"upcs": [1001], "start": None, "end": "2011-01-12"}, **allowed},
        {
            "request": "promo_plan_weekly",
            "params": {"upcs": [9999], "start": None, "end": None},
            "decision": "deny",
            "reason": "not_own_product",
            "rows": [],
        },
    ]


def test_no_collection_without_context(data_dir):
    tools = _tools(data_dir)
    with responder.task_results() as results:
        pass
    tools["shipments_weekly"]()
    assert results == []


def test_concurrent_contexts_do_not_mix(data_dir):
    tools = _tools(data_dir)

    async def work(upcs):
        with responder.task_results() as results:
            for _ in range(3):
                await asyncio.sleep(0)
                # ADK runs sync tools in a copied context, possibly in a worker thread.
                ctx = contextvars.copy_context()
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: ctx.run(tools["shipments_weekly"], upcs=upcs)
                )
            return results

    async def main():
        return await asyncio.gather(work([1001]), work([1002]))

    a, b = asyncio.run(main())
    assert [r["params"]["upcs"] for r in a] == [[1001]] * 3
    assert [r["params"]["upcs"] for r in b] == [[1002]] * 3
    assert {row["upc"] for r in a for row in r["rows"]} == {1001}


# --- agent ----------------------------------------------------------------------------


def test_agent_has_exactly_the_four_tools(data_dir):
    a = responder.build_responder_agent("GROCER", data_dir, AS_OF, model=ScriptedLlm())
    assert isinstance(a, LlmAgent)
    assert [t.__name__ for t in a.tools] == TOOL_NAMES


def test_default_model_matches_staff_agent(data_dir):
    from cpfr.manufacturer.agent import DEFAULT_MODEL

    assert responder.build_responder_agent("GROCER", data_dir).model == DEFAULT_MODEL


def test_instruction_has_no_braces_or_data(data_dir):
    a = responder.build_responder_agent("GROCER", data_dir, AS_OF)
    text = a.instruction
    assert text == responder.INSTRUCTION
    assert "{" not in text and "}" not in text
    for value in ("FLAKES", "LOOPS", "ACME FOODS", "1001", "1002", "2011", "GROCER"):
        assert value not in text
    for name in TOOL_NAMES + ["all", "any", "decision", "reason", "13 weeks"]:
        assert name in text


def test_agent_run_collects_tool_result(data_dir):
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    model = ScriptedLlm(script=[call("promo_plan_weekly", upcs=[1001], end="2011-01-12"), "done"])
    runner = InMemoryRunner(agent=responder.build_responder_agent("GROCER", data_dir, AS_OF, model=model))

    async def turn():
        session = await runner.session_service.create_session(app_name=runner.app_name, user_id="GROCER")
        with responder.task_results() as results:
            message = types.Content(role="user", parts=[types.Part(text="promo please")])
            async for _ in runner.run_async(user_id="GROCER", session_id=session.id, new_message=message):
                pass
        return results

    [item] = asyncio.run(turn())
    assert item["decision"] == "allow" and len(item["rows"]) == 2
    assert all(not isinstance(v, float) or not math.isnan(v) for r in item["rows"] for v in r.values())
