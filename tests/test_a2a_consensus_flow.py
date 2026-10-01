"""Consensus end to end: retailer run_consensus -> real manufacturer A2A server -> both saved files.

Everything is in-process and key-less, as in test_a2a_reverse_flow.py: the planner tools' httpx
client reaches the real manufacturer app through httpx.ASGITransport, and the manufacturer
responder model is the scripted fake that reads the fixed request sentence and calls the tool it
names. The retailer store is the conftest fixture (KELLOGG 1001, 1002; 6 weeks up to 2011-02-09);
the manufacturer files are built here on the same Wednesday grid so that the manufacturer
forecast is known by hand: a flat baseline per UPC, a lift of 2 learned from one past promoted
week, and planned future promotions that make flagged cells of both kinds plus unflagged ones.
The as-of week is the last fixture week, so the 13-week window is longer than the retailer's
6 weeks; manufacturer rows outside the window (older, or past as-of + 7 days) are outliers that
would change the forecast if they were read. The resend tests send a saved run again through
the planner's resend_consensus tool against the same real server.
"""

import asyncio
import datetime as dt
import inspect
import json
import re

import httpx
import pandas as pd
import pytest
from fakes import ScriptedLlm, texts
from starlette.responses import JSONResponse
from test_a2a_flow import _model_input
from test_a2a_reverse_flow import _TEMPLATE_RE, TOKEN, TOKENS, URL, answer_template
from test_retailer_consensus import retailer_values

from cpfr.manufacturer import audit as m_audit
from cpfr.manufacturer import forecast as m_forecast
from cpfr.manufacturer import server
from cpfr.retailer import audit as r_audit
from cpfr.retailer import forecast as retailer_forecast
from cpfr.retailer import planner


@pytest.fixture(autouse=True)
def current_retailer_model(monkeypatch):
    """Pin the retailer level blend off (the decision 0009 model) so hand-computed numbers hold."""
    monkeypatch.setattr(retailer_forecast, "LEVEL_WEIGHT", 0.0)


NAME = "KELLOGG"
OWN = (1001, 1002)
AS_OF = "2011-02-09"  # last fixture week
EFFECTIVE = dt.date.fromisoformat(AS_OF)
WEEK = dt.timedelta(days=7)
FUTURE = [(EFFECTIVE + WEEK * k).isoformat() for k in range(1, 14)]
WINDOW = [(EFFECTIVE - WEEK * k).isoformat() for k in range(12, -1, -1)]  # 13 sales weeks up to as-of
PAST_PROMO = "2011-01-12"  # promoted sales week inside the window, proxy = 2 x baseline

SAVE_KEYS = {"run_id", "as_of", "created_at", "manufacturer", "params", "delivered", "cells"}
CELL_KEYS = {"upc", "week_end_date", "retailer_forecast", "manufacturer_forecast", "rel_diff", "flagged",
             "consensus", "source"}

# Retailer baselines on the fixture (checked in test_retailer_forecast_is_what_we_expect): 1001 -> 220, 1002 -> 169.
# Mixed scenario: 1001 base 240 (~9% off -> average) with promotions in future weeks 2 and 5 (480 -> flagged,
# manufacturer); 1002 base 336 (~66% off -> flagged, retailer), a promotion in week 3 (672 -> manufacturer) and a
# sub-threshold plan row in week 4 (tpr 0.3: no lift, still flagged -> retailer).
MIXED_BASE = {1001: 240, 1002: 336}
MIXED_PLAN = {
    (1001, FUTURE[1]): (0.6, 0.0, 0.0),
    (1001, FUTURE[4]): (0.0, 0.0, 0.9),
    (1002, FUTURE[2]): (0.0, 0.6, 0.0),
    (1002, FUTURE[3]): (0.0, 0.0, 0.3),
}
MIXED_PROMO = {(1001, FUTURE[1]), (1001, FUTURE[4]), (1002, FUTURE[2])}
# Quiet scenario: both bases within 20% of the retailer's and nothing planned ahead -> no flagged cell.
QUIET_BASE = {1001: 240, 1002: 180}


def write_manufacturer(data_dir, base: dict[int, int], future_plan: dict):
    """manufacturer/{products,shipments,promo_plan}.parquet for KELLOGG 1001, 1002."""
    out = data_dir / "manufacturer"
    out.mkdir()
    pd.DataFrame(
        {
            "upc": list(OWN),
            "description": ["KELL FLAKES", "KELL LOOPS"],
            "manufacturer": [NAME, NAME],
            "category": ["COLD CEREAL", "COLD CEREAL"],
            "sub_category": ["ADULT CEREAL", "KIDS CEREAL"],
            "product_size": ["12 OZ", "10 OZ"],
        }
    ).to_parquet(out / "products.parquet")
    ships = []
    for upc, b in base.items():
        # Sales week s is replenished by shipment week s + 7 days.
        for s in WINDOW:
            ships.append((upc, dt.date.fromisoformat(s) + WEEK, 2 * b if s == PAST_PROMO else b))
        # Outliers: before the window, and a shipment past as-of + 7 days (never read).
        for k in range(13, 33):
            ships.append((upc, EFFECTIVE - WEEK * k + WEEK, 12_000))
        ships.append((upc, EFFECTIVE + 2 * WEEK, 24_000))
    pd.DataFrame(
        [(u, pd.Timestamp(w), units // 12, units) for u, w, units in ships],
        columns=["upc", "week_end_date", "cases", "units"],
    ).to_parquet(out / "shipments.parquet")
    plan_weeks = WINDOW + FUTURE + [(EFFECTIVE + WEEK * k).isoformat() for k in range(14, 20)]
    plan = []
    for upc in OWN:
        for w in plan_weeks:
            shares = (0.8, 0.0, 0.0) if w == PAST_PROMO else future_plan.get((upc, w), (0.0, 0.0, 0.0))
            plan.append((upc, pd.Timestamp(w), *shares, 0.2 if any(shares) else 0.0))
    pd.DataFrame(
        plan, columns=["upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"]
    ).to_parquet(out / "promo_plan.parquet")


@pytest.fixture(autouse=True)
def manufacturer_current_model(monkeypatch):
    """manufacturer_expected assumes the manufacturer switch constants of decision 0009."""
    monkeypatch.setattr(m_forecast, "LIFT_BASE", "current")
    monkeypatch.setattr(m_forecast, "POST_PROMO", False)
    monkeypatch.setattr(m_forecast, "LEVEL_WEIGHT", 0.0)
    monkeypatch.setattr(m_forecast, "LIFT_KINDS", "two")
    monkeypatch.setattr(m_forecast, "LIFT_MODEL", "kinds")


def manufacturer_expected(base, promo):
    """The manufacturer forecast by hand: baseline, x2 in meaningful planned promotion weeks."""
    return {(u, w): float(2 * base[u] if (u, w) in promo else base[u]) for u in OWN for w in FUTURE}


@pytest.fixture
def mixed_dir(retailer_data_dir):
    write_manufacturer(retailer_data_dir, MIXED_BASE, MIXED_PLAN)
    return retailer_data_dir


@pytest.fixture
def quiet_dir(retailer_data_dir):
    write_manufacturer(retailer_data_dir, QUIET_BASE, {})
    return retailer_data_dir


def _lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _saved(folder):
    return sorted(folder.glob("*.json")) if folder.exists() else []


def run_consensus(data_dir, manufacturer_model, sent=None, as_of=AS_OF):
    """One run_consensus call on the planner tools against a fresh in-process manufacturer app.

    `sent` collects the JSON-RPC bodies the retailer sent to the manufacturer.
    """

    async def record(request: httpx.Request):
        if sent is not None:
            sent.append(json.loads(request.content))

    async def go():
        app = server.create_app(data_dir, as_of=as_of, model=manufacturer_model, tokens=TOKENS)
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), timeout=30,
                                 event_hooks={"request": [record]})
        try:
            tools = planner.build_tools(data_dir, URL, TOKEN, NAME, as_of=as_of, http_client=http)
            return await {t.__name__: t for t in tools}["run_consensus"]()
        finally:
            await http.aclose()
            await app.state.request_handler.aclose()

    return asyncio.run(go())


def _walk(value, key=None):
    """(key, value) for every leaf in a JSON value, with the nearest dict key."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _walk(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v, key)
    else:
        yield key, value


def _sent_upcs(sent) -> set[int]:
    """Every UPC in the sent bodies: `upc` fields of data parts and the upcs slot of each text."""
    found = set()
    for body in sent:
        for key, value in _walk(body):
            if key == "upc":
                found.add(int(value))
            elif key == "text":
                match = _TEMPLATE_RE.fullmatch(value)
                assert match, value  # nothing but the fixed template ever travels as text
                if match.group(2) != "all":
                    found |= {int(u) for u in match.group(2).split(", ")}
    return found


# --- the full flow ---------------------------------------------------------------------------


def test_retailer_forecast_is_what_we_expect(retailer_data_dir):
    r, _ = retailer_values(retailer_data_dir, AS_OF)
    assert r == {(u, w): {1001: 220.0, 1002: 169.0}[u] for u in OWN for w in FUTURE}


def test_consensus_end_to_end(mixed_dir):
    manufacturer = ScriptedLlm(script=[answer_template, "forecast sent", answer_template, "plan sent"])
    sent = []
    out = run_consensus(mixed_dir, manufacturer, sent)

    assert (out["status"], out["reason"], out["as_of"], out["delivered"]) == ("completed", "ok", AS_OF, True)
    run_id = out["run_id"]

    # Both sides saved the same cells.
    [r_path] = _saved(mixed_dir / "retailer" / "consensus")
    [m_path] = _saved(mixed_dir / "manufacturer" / "consensus")
    assert r_path.name == m_path.name == f"{run_id}.json"
    r_saved, m_saved = json.loads(r_path.read_text()), json.loads(m_path.read_text())
    assert r_saved["cells"] == m_saved["cells"] == out["cells"]
    assert r_saved["delivered"] is True and r_saved["manufacturer"] == NAME

    # The retailer file holds the summary only: no evidence, no plan values.
    assert set(r_saved) == SAVE_KEYS
    assert all(set(c) == CELL_KEYS for c in r_saved["cells"])
    assert not re.search(r"evidence|share|avg_discount|baseline|lift", r_path.read_text())

    # Cell numbers: retailer from ① rows, manufacturer by hand, combined by the fixed rules.
    r, _ = retailer_values(mixed_dir, AS_OF)
    m = manufacturer_expected(MIXED_BASE, MIXED_PROMO)
    cells = {(c["upc"], c["week_end_date"]): c for c in r_saved["cells"]}
    assert set(cells) == {(u, w) for u in OWN for w in FUTURE}
    for key, c in cells.items():
        assert (c["retailer_forecast"], c["manufacturer_forecast"]) == (r[key], m[key])
        rf, mf = c["retailer_forecast"], c["manufacturer_forecast"]
        diff = abs(mf - rf) / ((mf + rf) / 2)
        assert c["rel_diff"] == pytest.approx(diff)
        assert c["flagged"] is (diff >= 0.2)
        if c["flagged"] and key in MIXED_PROMO:
            assert (c["source"], c["consensus"]) == ("manufacturer", mf)
        elif c["flagged"]:
            assert (c["source"], c["consensus"]) == ("retailer", rf)
        else:
            assert (c["source"], c["consensus"]) == ("average", (mf + rf) / 2)
    sources = {c["source"] for c in cells.values()}
    assert sources == {"manufacturer", "retailer", "average"}
    assert cells[(1002, FUTURE[3])]["source"] == "retailer"  # plan row below the promotion threshold
    assert out["flagged_cells"] == sum(c["flagged"] for c in cells.values()) == 2 + 13

    # Manufacturer audit: forecast, plan (flagged cells only), receive.
    m_lines = _lines(m_audit.audit_path(mixed_dir))
    assert [(l["request"], l["decision"], l["reason"], l["requester"]) for l in m_lines] == [
        ("forecast_weekly", "allow", "ok", "GROCER"),
        ("promo_plan_weekly", "allow", "ok", "GROCER"),
        ("consensus_receive", "allow", "ok", "GROCER"),
    ]
    assert m_lines[1]["params"] == {"upcs": list(OWN), "start": FUTURE[0], "end": FUTURE[-1]}
    assert m_lines[2]["rows"] == 26

    # Retailer audit: one consensus_push line.
    [push] = _lines(r_audit.audit_path(mixed_dir))
    assert (push["request"], push["requester"], push["decision"], push["rows"]) == ("consensus_push", NAME, "allow", 26)

    # The manufacturer model saw the two template sentences only, never the consensus message.
    assert len(manufacturer.requests) == 4
    user_texts = {t for req in manufacturer.requests for c in req.contents if c.role == "user"
                  for t in [p.text for p in c.parts or [] if p.text]}
    assert user_texts == {
        planner.REQUEST_TEMPLATE.format(request="forecast_weekly", upcs="all", start="any", end="any"),
        planner.REQUEST_TEMPLATE.format(request="promo_plan_weekly", upcs="1001, 1002", start=FUTURE[0],
                                        end=FUTURE[-1]),
    }
    seen = _model_input(manufacturer.requests)
    assert run_id not in seen
    assert not re.search(r"retailer_forecast|retailer_evidence|consensus\.v1|rel_diff", seen)
    assert "220" not in " ".join(t for req in manufacturer.requests for t in texts(req))

    # Three messages went out (two questions, one consensus), none naming a competitor UPC.
    assert len(sent) == 3
    assert _sent_upcs(sent) == set(OWN)


def add_display_week(mixed_dir):
    """1001 gets a past display week (display 0.7) at 4 x base besides the feature week at 2 x base."""
    display_week = pd.Timestamp(WINDOW[3])
    path = mixed_dir / "manufacturer" / "shipments.parquet"
    ships = pd.read_parquet(path)
    hit = (ships.upc == 1001) & (ships.week_end_date == display_week + WEEK)
    ships.loc[hit, ["cases", "units"]] = [4 * MIXED_BASE[1001] // 12, 4 * MIXED_BASE[1001]]
    ships.to_parquet(path)
    path = mixed_dir / "manufacturer" / "promo_plan.parquet"
    plan = pd.read_parquet(path)
    hit = (plan.upc == 1001) & (plan.week_end_date == display_week)
    plan.loc[hit, ["display_share", "avg_discount"]] = [0.7, 0.2]
    plan.to_parquet(path)


@pytest.mark.parametrize(("lift_kinds", "expected"), [("two", 720.0), ("four", 480.0), ("four_pooled", 480.0)])
def test_responder_and_receive_check_agree_under_lift_kinds(mixed_dir, monkeypatch, lift_kinds, expected):
    # 1001 gets a past display week at 4 x base besides the feature week at 2 x base. Its planned feature
    # week FUTURE[1] then has lift 3 (strong median) with "two" and 2 (its own feature weeks) otherwise.
    display_week = pd.Timestamp(WINDOW[3])
    path = mixed_dir / "manufacturer" / "shipments.parquet"
    ships = pd.read_parquet(path)
    hit = (ships.upc == 1001) & (ships.week_end_date == display_week + WEEK)
    ships.loc[hit, ["cases", "units"]] = [4 * MIXED_BASE[1001] // 12, 4 * MIXED_BASE[1001]]
    ships.to_parquet(path)
    path = mixed_dir / "manufacturer" / "promo_plan.parquet"
    plan = pd.read_parquet(path)
    hit = (plan.upc == 1001) & (plan.week_end_date == display_week)
    plan.loc[hit, ["display_share", "avg_discount"]] = [0.7, 0.2]
    plan.to_parquet(path)
    monkeypatch.setattr(m_forecast, "LIFT_KINDS", lift_kinds)

    out = run_consensus(mixed_dir, ScriptedLlm(script=[answer_template, "forecast sent", answer_template, "plan sent"]))
    # The receive check recomputes the same function, so the responder's values are accepted.
    assert (out["status"], out["reason"], out["delivered"]) == ("completed", "ok", True)
    cells = {(c["upc"], c["week_end_date"]): c for c in out["cells"]}
    assert cells[(1001, FUTURE[1])]["manufacturer_forecast"] == expected
    assert _lines(m_audit.audit_path(mixed_dir))[-1]["reason"] == "ok"
    [m_path] = _saved(mixed_dir / "manufacturer" / "consensus")
    assert json.loads(m_path.read_text())["cells"] == out["cells"]


def test_responder_and_receive_check_agree_under_a_regression_lift(mixed_dir, monkeypatch):
    # Fit weeks over both UPCs (display share, ratio): 1001 (0, 2) and (0.7, 4), 1002 (0, 2). With one week
    # per coefficient the pooled display fit is exact: log r = log 2 + d log 2 / 0.7, clamped to [2, 4].
    add_display_week(mixed_dir)
    monkeypatch.setattr(m_forecast, "LIFT_MODEL", "display")
    monkeypatch.setattr(m_forecast, "LIFT_INTERCEPT", "pooled")
    monkeypatch.setattr(m_forecast, "LIFT_MIN_WEEKS_PER_COEF", 1)

    out = run_consensus(mixed_dir, ScriptedLlm(script=[answer_template, "forecast sent", answer_template, "plan sent"]))
    assert (out["status"], out["reason"], out["delivered"]) == ("completed", "ok", True)
    cells = {(c["upc"], c["week_end_date"]): c for c in out["cells"]}
    assert cells[(1001, FUTURE[1])]["manufacturer_forecast"] == pytest.approx(480.0, rel=1e-9)  # display 0
    assert cells[(1002, FUTURE[2])]["manufacturer_forecast"] == pytest.approx(336 * 2 ** (1 + 0.6 / 0.7), rel=1e-9)
    ships = pd.read_parquet(mixed_dir / "manufacturer" / "shipments.parquet")
    plan = pd.read_parquet(mixed_dir / "manufacturer" / "promo_plan.parquet")
    sources = m_forecast.lift_sources(ships, plan, OWN, EFFECTIVE)
    assert set(sources[sources.lift_source != "none"].lift_source) == {"regression"}
    assert _lines(m_audit.audit_path(mixed_dir))[-1]["reason"] == "ok"
    [m_path] = _saved(mixed_dir / "manufacturer" / "consensus")
    assert json.loads(m_path.read_text())["cells"] == out["cells"]


@pytest.mark.parametrize(
    ("switch", "value", "price_forecast", "price_source"),
    [("LIFT_PRICE", "kinds", 720.0, "price"), ("LIFT_SMEAR", True, 480.0, "regression"),
     ("LIFT_HALF_LIFE_WEEKS", 52, 480.0, "regression")],
)
def test_responder_and_receive_check_agree_under_the_fit_switches(
    mixed_dir, monkeypatch, switch, value, price_forecast, price_source
):
    # The regression lift setup above with one fit switch on. The fit is exact, so the smear is 1 and the
    # weights move nothing. 1001's planned price week FUTURE[4] (display 0) is fitted at 2 (480); with
    # LIFT_PRICE "kinds" it takes the "two" lift of a UPC without past price weeks: median(2, 4) = 3 (720).
    add_display_week(mixed_dir)
    monkeypatch.setattr(m_forecast, "LIFT_MODEL", "display")
    monkeypatch.setattr(m_forecast, "LIFT_INTERCEPT", "pooled")
    monkeypatch.setattr(m_forecast, "LIFT_MIN_WEEKS_PER_COEF", 1)
    monkeypatch.setattr(m_forecast, "LIFT_PRICE", "regression")
    monkeypatch.setattr(m_forecast, "LIFT_SMEAR", False)
    monkeypatch.setattr(m_forecast, "LIFT_HALF_LIFE_WEEKS", None)
    monkeypatch.setattr(m_forecast, switch, value)

    out = run_consensus(mixed_dir, ScriptedLlm(script=[answer_template, "forecast sent", answer_template, "plan sent"]))
    assert (out["status"], out["reason"], out["delivered"]) == ("completed", "ok", True)
    cells = {(c["upc"], c["week_end_date"]): c for c in out["cells"]}
    assert cells[(1001, FUTURE[1])]["manufacturer_forecast"] == pytest.approx(480.0, rel=1e-9)
    assert cells[(1001, FUTURE[4])]["manufacturer_forecast"] == pytest.approx(price_forecast, rel=1e-9)
    assert cells[(1002, FUTURE[2])]["manufacturer_forecast"] == pytest.approx(336 * 2 ** (1 + 0.6 / 0.7), rel=1e-9)
    ships = pd.read_parquet(mixed_dir / "manufacturer" / "shipments.parquet")
    plan = pd.read_parquet(mixed_dir / "manufacturer" / "promo_plan.parquet")
    sources = m_forecast.lift_sources(ships, plan, OWN, EFFECTIVE)
    by_cell = {(u, w.date().isoformat()): v for u, w, v in sources.itertuples(index=False)}
    assert by_cell[(1001, FUTURE[4])] == price_source
    assert by_cell[(1001, FUTURE[1])] == by_cell[(1002, FUTURE[2])] == "regression"
    assert _lines(m_audit.audit_path(mixed_dir))[-1]["reason"] == "ok"
    [m_path] = _saved(mixed_dir / "manufacturer" / "consensus")
    assert json.loads(m_path.read_text())["cells"] == out["cells"]


def test_no_flagged_cells_skips_the_plan_question(quiet_dir):
    manufacturer = ScriptedLlm(script=[answer_template, "forecast sent"])
    out = run_consensus(quiet_dir, manufacturer)

    assert (out["status"], out["delivered"], out["flagged_cells"]) == ("completed", True, 0)
    assert {c["source"] for c in out["cells"]} == {"average"}
    assert [l["request"] for l in _lines(m_audit.audit_path(quiet_dir))] == ["forecast_weekly", "consensus_receive"]
    assert [l["request"] for l in _lines(r_audit.audit_path(quiet_dir))] == ["consensus_push"]
    [r_path] = _saved(quiet_dir / "retailer" / "consensus")
    [m_path] = _saved(quiet_dir / "manufacturer" / "consensus")
    assert json.loads(r_path.read_text())["cells"] == json.loads(m_path.read_text())["cells"]
    assert len(manufacturer.requests) == 2


def test_manufacturer_model_without_tool_call_aborts_without_trace(mixed_dir):
    manufacturer = ScriptedLlm(script=["I would rather not share a forecast."])
    sent = []
    out = run_consensus(mixed_dir, manufacturer, sent)

    assert (out["status"], out["reason"], out["run_id"], out["delivered"], out["cells"]) == (
        "aborted", "manufacturer_failed", None, None, [])
    assert len(sent) == 1  # the forecast question only; no plan question, no consensus message
    assert _saved(mixed_dir / "retailer" / "consensus") == []
    assert _saved(mixed_dir / "manufacturer" / "consensus") == []
    assert not any(l["request"] == "consensus_push" for l in _lines(r_audit.audit_path(mixed_dir)))
    assert _lines(m_audit.audit_path(mixed_dir)) == []


# --- resend against the real manufacturer server ---------------------------------------------


def reject_consensus_message(app):
    """The real app, except that a request carrying the consensus message gets 401 (questions pass)."""

    async def wrapped(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        messages = []
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request" or not message.get("more_body"):
                break
        body = b"".join(m.get("body", b"") for m in messages)
        if b"cpfr.consensus.v1" in body:
            return await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
        pending = iter(messages)

        async def replay():
            return next(pending, None) or await receive()

        await app(scope, replay, send)

    return wrapped


def planner_call(data_dir, manufacturer_model, tool, *args, wrap=None, manufacturer_as_of=AS_OF):
    """One planner tool call against a fresh in-process manufacturer app (optionally wrapped)."""

    async def go():
        app = server.create_app(data_dir, as_of=manufacturer_as_of, model=manufacturer_model, tokens=TOKENS)
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=wrap(app) if wrap else app), timeout=30)
        try:
            tools = planner.build_tools(data_dir, URL, TOKEN, NAME, as_of=AS_OF, http_client=http)
            out = {t.__name__: t for t in tools}[tool](*args)
            return await out if inspect.isawaitable(out) else out
        finally:
            await http.aclose()
            await app.state.request_handler.aclose()

    return asyncio.run(go())


def _record(data_dir, run_id):
    return json.loads((data_dir / "retailer" / "consensus" / f"{run_id}.json").read_text())


def _set_delivered(data_dir, run_id, value):
    path = data_dir / "retailer" / "consensus" / f"{run_id}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "delivered": value}, indent=2))


def test_resend_after_a_rejected_consensus_message(mixed_dir):
    first = ScriptedLlm(script=[answer_template, "forecast sent", answer_template, "plan sent"])
    out = planner_call(mixed_dir, first, "run_consensus", wrap=reject_consensus_message)
    assert (out["status"], out["delivered"]) == ("completed", False)
    run_id = out["run_id"]
    assert _record(mixed_dir, run_id)["delivered"] is False
    assert _saved(mixed_dir / "manufacturer" / "consensus") == []
    listed = planner_call(mixed_dir, ScriptedLlm(script=[]), "list_undelivered_consensus")
    assert [r["run_id"] for r in listed["runs"]] == [run_id]

    again = planner_call(mixed_dir, ScriptedLlm(script=[answer_template, "forecast sent"]), "resend_consensus", run_id)
    assert again == {"run_id": run_id, "status": "sent", "reason": "ok", "delivered": True}
    record = _record(mixed_dir, run_id)
    assert record["delivered"] is True and record["cells"] == out["cells"]
    [m_path] = _saved(mixed_dir / "manufacturer" / "consensus")
    assert m_path.name == f"{run_id}.json" and json.loads(m_path.read_text())["cells"] == record["cells"]
    assert [l["request"] for l in _lines(r_audit.audit_path(mixed_dir))] == ["consensus_push", "consensus_resend"]
    assert planner_call(mixed_dir, ScriptedLlm(script=[]), "list_undelivered_consensus") == {"runs": []}


@pytest.mark.parametrize("manufacturer_as_of", [AS_OF, "2011-02-02"], ids=["same as-of", "earlier as-of"])
def test_resend_after_a_lost_receipt_is_already_received(mixed_dir, manufacturer_as_of):
    first = ScriptedLlm(script=[answer_template, "forecast sent", answer_template, "plan sent"])
    out = planner_call(mixed_dir, first, "run_consensus")
    assert out["delivered"] is True
    run_id = out["run_id"]
    _set_delivered(mixed_dir, run_id, False)  # the receipt was lost on the way back

    again = planner_call(mixed_dir, ScriptedLlm(script=[answer_template, "forecast sent"]), "resend_consensus", run_id,
                         manufacturer_as_of=manufacturer_as_of)
    assert again == {"run_id": run_id, "status": "sent", "reason": "already_received", "delivered": True}
    assert _record(mixed_dir, run_id)["delivered"] is True
    assert len(_saved(mixed_dir / "manufacturer" / "consensus")) == 1
