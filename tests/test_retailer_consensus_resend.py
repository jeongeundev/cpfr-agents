"""Consensus resend, the delivered judgement and the undelivered-run list.

Reuses the fake manufacturer of test_retailer_consensus.py (httpx.ASGITransport, no port). The
`ask`/`push` pair handed to `consensus.resend` is the planner's own, captured by intercepting
`consensus.run` once, so the wiring matches what `run_consensus` passes.
"""

import asyncio
import json
import uuid
from pathlib import Path

import pytest

from cpfr.retailer import audit, consensus, planner
from test_retailer_consensus import (  # noqa: F401  (current_retailer_model is an autouse fixture)
    AS_OF,
    CELL_KEYS,
    FREE_TEXT,
    MESSAGE_KEYS,
    NAME,
    OWN,
    SAVE_KEYS,
    TOKEN,
    URL,
    FakeManufacturer,
    _answer,
    ENV,
    _set_env,
    current_retailer_model,
    forecast_row,
    good_receipt,
    result,
    run,
    saved,
    weeks,
)

RESEND_KEYS = {"run_id", "status", "reason", "delivered"}
OTHER_RUN = "0f8fad5b-d9cb-469f-a165-70867728950e"


def receipt_of(decision, reason, state="failed", run_id=None):
    return lambda p: (state, [[{"run_id": run_id or p["run_id"], "decision": decision, "reason": reason}]])


def audit_text(data_dir):
    path = audit.audit_path(data_dir)
    return path.read_text() if path.exists() else ""


def audit_lines(data_dir, request):
    return [row for row in map(json.loads, audit_text(data_dir).splitlines()) if row["request"] == request]


def channels(data_dir, fake, as_of=AS_OF):
    """The keyword arguments the planner's run_consensus passes to consensus.run (ask, push, ...)."""
    captured = {}

    async def capture(**kwargs):
        captured.update(kwargs)
        return {}

    tools = planner.build_tools(data_dir, URL, TOKEN, NAME, as_of=as_of, http_client=fake.client())
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(consensus, "run", capture)
        asyncio.run({t.__name__: t for t in tools}["run_consensus"]())
    return captured


def resend(data_dir, fake, run_id, as_of=AS_OF, name=NAME):
    kwargs = channels(data_dir, fake, as_of)
    kwargs["manufacturer_name"] = name
    return asyncio.run(consensus.resend(**kwargs, run_id=run_id))


def record_path(data_dir, run_id):
    return Path(data_dir) / "retailer" / "consensus" / f"{run_id}.json"


@pytest.fixture
def undelivered(retailer_data_dir):
    """One saved run the manufacturer refused (invalid_request): (run result, first fake, file text)."""
    first = FakeManufacturer(retailer_data_dir, receipt=receipt_of("deny", "invalid_request"))
    got = run(retailer_data_dir, first)
    assert got["status"] == "completed" and got["delivered"] is False
    return got, first, record_path(retailer_data_dir, got["run_id"]).read_text()


# --- delivered judgement in run ------------------------------------------------------------------

JUDGEMENT = {
    "completed allow/ok": (good_receipt, True),
    "failed deny/duplicate_run": (receipt_of("deny", "duplicate_run"), True),
    "duplicate_run with another run_id": (receipt_of("deny", "duplicate_run", run_id=OTHER_RUN), False),
    "duplicate_run on completed": (receipt_of("deny", "duplicate_run", state="completed"), False),
    "failed deny/forecast_mismatch": (receipt_of("deny", "forecast_mismatch"), False),
    "failed allow/duplicate_run": (receipt_of("allow", "duplicate_run"), False),
    "two duplicate_run receipts": (
        lambda p: ("failed", [receipt_of("deny", "duplicate_run")(p)[1][0]] * 2), False
    ),
    "two duplicate_run data parts": (
        lambda p: ("failed", [receipt_of("deny", "duplicate_run")(p)[1][0] * 2]), False
    ),
}


@pytest.mark.parametrize("receipt, delivered", JUDGEMENT.values(), ids=JUDGEMENT.keys())
def test_run_delivered_judgement(retailer_data_dir, receipt, delivered):
    got = run(retailer_data_dir, FakeManufacturer(retailer_data_dir, receipt=receipt))
    assert got["status"] == "completed" and got["reason"] == "ok" and got["delivered"] is delivered
    (path,) = saved(retailer_data_dir)
    assert json.loads(path.read_text())["delivered"] is delivered


# --- resend: refusals ----------------------------------------------------------------------------


def _assert_refused(data_dir, fake, got, run_id, reason, delivered, record_text, audit_before):
    assert set(got) == RESEND_KEYS
    assert got == {"run_id": run_id, "status": "refused", "reason": reason, "delivered": delivered}
    assert fake.pushed == []
    assert audit_text(data_dir) == audit_before
    if record_text is not None:
        assert len(saved(data_dir)) == 1
        assert saved(data_dir)[0].read_text() == record_text


@pytest.mark.parametrize(
    "bad",
    ["", "not-a-uuid", "../audit", OTHER_RUN.upper(), "{" + OTHER_RUN + "}", OTHER_RUN.replace("-", ""), OTHER_RUN],
)
def test_resend_unknown_run_is_not_found(retailer_data_dir, undelivered, bad):
    _, _, text = undelivered
    before = audit_text(retailer_data_dir)
    fake = FakeManufacturer(retailer_data_dir)
    got = resend(retailer_data_dir, fake, bad)
    _assert_refused(retailer_data_dir, fake, got, bad, "not_found", None, text, before)
    assert fake.http_requests == 0


@pytest.mark.parametrize("bad", [None, 7, ["x"]])
def test_resend_non_string_run_id_is_not_found_with_null(retailer_data_dir, undelivered, bad):
    _, _, text = undelivered
    before = audit_text(retailer_data_dir)
    fake = FakeManufacturer(retailer_data_dir)
    got = resend(retailer_data_dir, fake, bad)
    _assert_refused(retailer_data_dir, fake, got, None, "not_found", None, text, before)


def test_resend_without_consensus_dir_is_not_found(retailer_data_dir):
    fake = FakeManufacturer(retailer_data_dir)
    got = resend(retailer_data_dir, fake, OTHER_RUN)
    _assert_refused(retailer_data_dir, fake, got, OTHER_RUN, "not_found", None, None, "")
    assert not (Path(retailer_data_dir) / "retailer" / "consensus").exists()


def test_resend_other_manufacturer(retailer_data_dir, undelivered):
    got, _, text = undelivered
    before = audit_text(retailer_data_dir)
    fake = FakeManufacturer(retailer_data_dir)
    out = resend(retailer_data_dir, fake, got["run_id"], name="GENERAL MI")
    _assert_refused(retailer_data_dir, fake, out, got["run_id"], "manufacturer_mismatch", False, text, before)
    assert fake.http_requests == 0


def test_resend_already_delivered(retailer_data_dir):
    got = run(retailer_data_dir, FakeManufacturer(retailer_data_dir))
    assert got["delivered"] is True
    text = record_path(retailer_data_dir, got["run_id"]).read_text()
    before = audit_text(retailer_data_dir)
    fake = FakeManufacturer(retailer_data_dir)
    out = resend(retailer_data_dir, fake, got["run_id"])
    _assert_refused(retailer_data_dir, fake, out, got["run_id"], "already_delivered", True, text, before)
    assert fake.http_requests == 0


def test_resend_as_of_changed(retailer_data_dir, undelivered):
    got, _, text = undelivered
    before = audit_text(retailer_data_dir)
    for as_of in ("2011-01-19", None):
        fake = FakeManufacturer(retailer_data_dir, effective="2011-01-19", as_of=as_of)
        out = resend(retailer_data_dir, fake, got["run_id"], as_of=as_of)
        _assert_refused(retailer_data_dir, fake, out, got["run_id"], "as_of_changed", False, text, before)
        assert fake.http_requests == 0


def test_resend_forecast_value_changed(retailer_data_dir, undelivered, monkeypatch):
    got, _, text = undelivered
    before = audit_text(retailer_data_dir)
    real = consensus.forecast

    def shifted(rows, upcs, effective):
        frame, evidence = real(rows, upcs, effective)
        frame.loc[frame.index[-1], "retailer_forecast"] *= 1 + 1e-6
        return frame, evidence

    monkeypatch.setattr(consensus, "forecast", shifted)
    fake = FakeManufacturer(retailer_data_dir)
    out = resend(retailer_data_dir, fake, got["run_id"])
    _assert_refused(retailer_data_dir, fake, out, got["run_id"], "forecast_changed", False, text, before)
    assert fake.http_requests == 0


def test_resend_forecast_cell_set_changed(retailer_data_dir, undelivered, monkeypatch):
    got, _, text = undelivered
    before = audit_text(retailer_data_dir)
    real = consensus.forecast

    def only_first(rows, upcs, effective):
        return real(rows[rows.upc == 1001], upcs, effective)

    monkeypatch.setattr(consensus, "forecast", only_first)
    fake = FakeManufacturer(retailer_data_dir)
    out = resend(retailer_data_dir, fake, got["run_id"])
    _assert_refused(retailer_data_dir, fake, out, got["run_id"], "forecast_changed", False, text, before)


def test_resend_forecast_within_tolerance_is_sent(retailer_data_dir, undelivered, monkeypatch):
    got, _, _ = undelivered
    real = consensus.forecast

    def nudged(rows, upcs, effective):
        frame, evidence = real(rows, upcs, effective)
        frame["retailer_forecast"] = frame["retailer_forecast"] * (1 + 1e-12)
        return frame, evidence

    monkeypatch.setattr(consensus, "forecast", nudged)
    out = resend(retailer_data_dir, FakeManufacturer(retailer_data_dir), got["run_id"])
    assert out["status"] == "sent" and out["delivered"] is True


F = "forecast_weekly"
P = "promo_plan_weekly"
OTHER_UPC_ROWS = [forecast_row(1001, weeks(AS_OF)[0], 1.0), forecast_row(2001, weeks(AS_OF)[0], 1.0)]
RECIPIENT_REFUSALS = {
    "task failed": (_answer(F, [forecast_row(1001, weeks(AS_OF)[0], 1.0)], state="failed"), "manufacturer_failed"),
    "zero results": (_answer(F, results=[]), "manufacturer_failed"),
    "two results": (_answer(F, results=[result(F, OTHER_UPC_ROWS[:1])] * 2), "manufacturer_failed"),
    "wrong request": (_answer(F, results=[result(P, [])]), "manufacturer_failed"),
    "denied": (_answer(F, [], decision="deny", reason="beyond_horizon"), "manufacturer_denied"),
    "no rows": (_answer(F, []), "recipient_mismatch"),
    "competitor row": (_answer(F, OTHER_UPC_ROWS), "recipient_mismatch"),
}


@pytest.mark.parametrize("answers, reason", RECIPIENT_REFUSALS.values(), ids=RECIPIENT_REFUSALS.keys())
def test_resend_recipient_check_refusals(retailer_data_dir, undelivered, answers, reason):
    got, _, text = undelivered
    before = audit_text(retailer_data_dir)
    fake = FakeManufacturer(retailer_data_dir, answers=answers)
    out = resend(retailer_data_dir, fake, got["run_id"])
    _assert_refused(retailer_data_dir, fake, out, got["run_id"], reason, False, text, before)
    assert len(fake.asked) == 1
    assert fake.asked[0] == planner.REQUEST_TEMPLATE.format(request=F, upcs="all", start="any", end="any")


def test_resend_unauthorized_question_is_manufacturer_failed(retailer_data_dir, undelivered):
    got, _, text = undelivered
    before = audit_text(retailer_data_dir)
    fake = FakeManufacturer(retailer_data_dir, authorized_requests=0)
    out = resend(retailer_data_dir, fake, got["run_id"])
    _assert_refused(retailer_data_dir, fake, out, got["run_id"], "manufacturer_failed", False, text, before)


def test_recipient_check_ignores_as_of_mismatch_and_numbers(retailer_data_dir, undelivered):
    got, _, _ = undelivered
    rows = [forecast_row(1001, weeks(AS_OF)[0], 999.0)]
    fake = FakeManufacturer(retailer_data_dir, as_of="2011-02-02", answers=_answer(F, rows))
    out = resend(retailer_data_dir, fake, got["run_id"])
    assert out == {"run_id": got["run_id"], "status": "sent", "reason": "ok", "delivered": True}


# --- resend: sent --------------------------------------------------------------------------------


def test_delivered_resend_flips_only_delivered(retailer_data_dir, undelivered):
    got, first, text = undelivered
    push_before = audit_lines(retailer_data_dir, "consensus_push")
    fake = FakeManufacturer(retailer_data_dir)
    out = resend(retailer_data_dir, fake, got["run_id"])
    assert set(out) == RESEND_KEYS
    assert out == {"run_id": got["run_id"], "status": "sent", "reason": "ok", "delivered": True}

    # Only the delivered flag changed; every other byte of the record is the same.
    (path,) = saved(retailer_data_dir)
    after = path.read_text()
    assert after == text.replace('"delivered": false', '"delivered": true', 1)
    body, original = json.loads(after), json.loads(text)
    assert set(body) == SAVE_KEYS and list(body) == list(original)
    assert {k: v for k, v in body.items() if k != "delivered"} == {k: v for k, v in original.items() if k != "delivered"}
    assert body["delivered"] is True
    assert not [p for p in path.parent.iterdir() if p.suffix != ".json"]  # no temp file left

    # One resend line, no new push line.
    assert audit_lines(retailer_data_dir, "consensus_push") == push_before
    (line,) = audit_lines(retailer_data_dir, "consensus_resend")
    w = weeks(AS_OF)
    assert line["requester"] == NAME and line["as_of"] == AS_OF
    assert (line["decision"], line["reason"]) == ("allow", "ok")
    assert line["params"] == {"upcs": [1001, 1002], "category": None, "start": w[0], "end": w[-1]}
    assert line["rows"] == 26
    assert line["suppressed_cells"] is None and line["suppressed_weeks"] is None and line["approval_id"] is None
    assert set(line) == set(push_before[0])

    # The message is the record plus the recomputed evidence, as in the first send.
    (sent,) = fake.pushed
    sent, original_sent = planner._unproto(sent), planner._unproto(first.pushed[0])
    assert set(sent) == MESSAGE_KEYS
    assert sent["kind"] == "cpfr.consensus.v1"
    assert sent["run_id"] == original["run_id"] and sent["created_at"] == original["created_at"]
    assert sent["as_of"] == original["as_of"] and sent["params"] == original["params"]
    assert sent["cells"] == original["cells"] and all(set(c) == CELL_KEYS for c in sent["cells"])
    assert sent["retailer_evidence"] == original_sent["retailer_evidence"]
    assert sent == original_sent
    assert len(fake.messages[-1]) == 1 and fake.messages[-1][0].HasField("data")


def test_audit_is_written_before_the_resend(retailer_data_dir, undelivered):
    got, _, _ = undelivered
    seen = []

    def receipt(payload):
        seen.append(len(audit_lines(retailer_data_dir, "consensus_resend")))
        return good_receipt(payload)

    resend(retailer_data_dir, FakeManufacturer(retailer_data_dir, receipt=receipt), got["run_id"])
    assert seen == [1]


def test_duplicate_run_is_already_received_and_flips(retailer_data_dir, undelivered):
    got, _, text = undelivered
    fake = FakeManufacturer(retailer_data_dir, receipt=receipt_of("deny", "duplicate_run"))
    out = resend(retailer_data_dir, fake, got["run_id"])
    assert out == {"run_id": got["run_id"], "status": "sent", "reason": "already_received", "delivered": True}
    assert saved(retailer_data_dir)[0].read_text() == text.replace('"delivered": false', '"delivered": true', 1)
    assert consensus.list_undelivered(retailer_data_dir, NAME) == {"runs": []}


def test_second_resend_after_delivery_is_refused(retailer_data_dir, undelivered):
    got, _, _ = undelivered
    resend(retailer_data_dir, FakeManufacturer(retailer_data_dir), got["run_id"])
    fake = FakeManufacturer(retailer_data_dir)
    out = resend(retailer_data_dir, fake, got["run_id"])
    assert out["status"] == "refused" and out["reason"] == "already_delivered" and fake.pushed == []


UNDELIVERED = {
    "invalid_request": (receipt_of("deny", "invalid_request"), "invalid_request"),
    "not_own_product": (receipt_of("deny", "not_own_product"), "not_own_product"),
    "as_of_mismatch": (receipt_of("deny", "as_of_mismatch"), "as_of_mismatch"),
    "forecast_mismatch": (receipt_of("deny", "forecast_mismatch"), "forecast_mismatch"),
    "unknown reason": (receipt_of("deny", FREE_TEXT), "not_confirmed"),
    "unknown short reason": (receipt_of("deny", "invalid_message"), "not_confirmed"),
    "reason not a string": (receipt_of("deny", ["invalid_request"]), "not_confirmed"),
    "known reason with another run_id": (receipt_of("deny", "forecast_mismatch", run_id=OTHER_RUN), "not_confirmed"),
    "known reason as allow": (receipt_of("allow", "forecast_mismatch"), "not_confirmed"),
    "two receipts": (lambda p: ("failed", [receipt_of("deny", "forecast_mismatch")(p)[1][0]] * 2), "not_confirmed"),
    "two data parts": (lambda p: ("failed", [receipt_of("deny", "forecast_mismatch")(p)[1][0] * 2]), "not_confirmed"),
    "no receipt": (lambda p: ("failed", []), "not_confirmed"),
    "duplicate_run on completed": (receipt_of("deny", "duplicate_run", state="completed"), "not_confirmed"),
    "allow/ok on failed": (receipt_of("allow", "ok", state="failed"), "not_confirmed"),
}


@pytest.mark.parametrize("receipt, reason", UNDELIVERED.values(), ids=UNDELIVERED.keys())
def test_undelivered_resend_keeps_the_record(retailer_data_dir, undelivered, receipt, reason):
    got, _, text = undelivered
    fake = FakeManufacturer(retailer_data_dir, receipt=receipt)
    out = resend(retailer_data_dir, fake, got["run_id"])
    assert out == {"run_id": got["run_id"], "status": "sent", "reason": reason, "delivered": False}
    assert len(fake.pushed) == 1
    assert saved(retailer_data_dir)[0].read_text() == text
    assert len(audit_lines(retailer_data_dir, "consensus_resend")) == 1
    assert FREE_TEXT not in json.dumps(out)


def test_unauthorized_push_is_not_confirmed(retailer_data_dir, undelivered):
    got, _, text = undelivered
    fake = FakeManufacturer(retailer_data_dir, authorized_requests=1)
    out = resend(retailer_data_dir, fake, got["run_id"])
    assert out == {"run_id": got["run_id"], "status": "sent", "reason": "not_confirmed", "delivered": False}
    assert fake.pushed == [] and fake.http_requests == 2
    assert saved(retailer_data_dir)[0].read_text() == text
    assert len(audit_lines(retailer_data_dir, "consensus_resend")) == 1


def test_push_exception_is_not_confirmed(retailer_data_dir, undelivered):
    got, _, text = undelivered
    kwargs = channels(retailer_data_dir, FakeManufacturer(retailer_data_dir))

    async def broken(payload):
        raise ConnectionError("down")

    kwargs["push"] = broken
    out = asyncio.run(consensus.resend(**kwargs, run_id=got["run_id"]))
    assert out == {"run_id": got["run_id"], "status": "sent", "reason": "not_confirmed", "delivered": False}
    assert saved(retailer_data_dir)[0].read_text() == text


def test_push_without_task_is_not_confirmed(retailer_data_dir, undelivered):
    got, _, text = undelivered
    kwargs = channels(retailer_data_dir, FakeManufacturer(retailer_data_dir))

    async def silent(payload):
        return None

    kwargs["push"] = silent
    out = asyncio.run(consensus.resend(**kwargs, run_id=got["run_id"]))
    assert out["reason"] == "not_confirmed" and out["delivered"] is False
    assert saved(retailer_data_dir)[0].read_text() == text


def test_resend_audit_failure_sends_nothing(retailer_data_dir, undelivered, monkeypatch):
    got, _, text = undelivered
    before = audit_text(retailer_data_dir)

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(consensus.audit, "record", broken)
    fake = FakeManufacturer(retailer_data_dir)
    with pytest.raises(OSError):
        resend(retailer_data_dir, fake, got["run_id"])
    assert fake.pushed == [] and len(fake.asked) == 1
    assert saved(retailer_data_dir)[0].read_text() == text
    assert audit_text(retailer_data_dir) == before


def test_resend_unset_as_of(retailer_data_dir):
    first = FakeManufacturer(retailer_data_dir, effective="2011-02-09", as_of=None,
                             receipt=receipt_of("deny", "invalid_request"))
    got = run(retailer_data_dir, first, as_of=None)
    assert got["as_of"] is None and got["delivered"] is False
    fake = FakeManufacturer(retailer_data_dir, effective="2011-02-09", as_of=None)
    out = resend(retailer_data_dir, fake, got["run_id"], as_of=None)
    assert out == {"run_id": got["run_id"], "status": "sent", "reason": "ok", "delivered": True}
    assert fake.pushed[0]["as_of"] is None
    assert audit_lines(retailer_data_dir, "consensus_resend")[0]["as_of"] is None


# --- list_undelivered ----------------------------------------------------------------------------


def _write(data_dir, run_id, created_at, manufacturer=NAME, delivered=False, as_of=AS_OF):
    folder = Path(data_dir) / "retailer" / "consensus"
    folder.mkdir(exist_ok=True)
    record = {"run_id": run_id, "as_of": as_of, "created_at": created_at, "manufacturer": manufacturer,
              "params": {"diff_threshold": 0.2, "promo_threshold": 0.5}, "delivered": delivered,
              "cells": [{"upc": 1001, "week_end_date": "2011-02-02", "retailer_forecast": 1.0,
                         "manufacturer_forecast": 1.0, "rel_diff": 0.0, "flagged": False, "consensus": 1.0,
                         "source": "average"}]}
    (folder / f"{run_id}.json").write_text(json.dumps(record, indent=2))


def test_list_undelivered_missing_dir_is_empty(retailer_data_dir):
    assert consensus.list_undelivered(retailer_data_dir, NAME) == {"runs": []}


def test_list_undelivered_filters_and_orders(retailer_data_dir):
    ids = sorted(str(uuid.uuid4()) for _ in range(5))
    _write(retailer_data_dir, ids[4], "2026-01-01T00:00:01+00:00")
    _write(retailer_data_dir, ids[3], "2026-01-01T00:00:00+00:00", as_of=None)
    _write(retailer_data_dir, ids[0], "2026-01-01T00:00:01+00:00")
    _write(retailer_data_dir, ids[1], "2025-01-01T00:00:00+00:00", manufacturer="GENERAL MI")
    _write(retailer_data_dir, ids[2], "2025-01-01T00:00:00+00:00", delivered=True)
    got = consensus.list_undelivered(retailer_data_dir, NAME)
    assert got == {"runs": [
        {"run_id": ids[3], "as_of": None, "created_at": "2026-01-01T00:00:00+00:00"},
        {"run_id": ids[0], "as_of": AS_OF, "created_at": "2026-01-01T00:00:01+00:00"},
        {"run_id": ids[4], "as_of": AS_OF, "created_at": "2026-01-01T00:00:01+00:00"},
    ]}
    assert all(set(r) == {"run_id", "as_of", "created_at"} for r in got["runs"])
    assert "1.0" not in json.dumps(got) and "cells" not in json.dumps(got)


def test_list_undelivered_after_real_runs(retailer_data_dir, undelivered):
    got, _, _ = undelivered
    run(retailer_data_dir, FakeManufacturer(retailer_data_dir))  # delivered: not listed
    record = json.loads(record_path(retailer_data_dir, got["run_id"]).read_text())
    assert consensus.list_undelivered(retailer_data_dir, NAME) == {
        "runs": [{"run_id": got["run_id"], "as_of": AS_OF, "created_at": record["created_at"]}]
    }
    assert consensus.list_undelivered(retailer_data_dir, "GENERAL MI") == {"runs": []}
    resend(retailer_data_dir, FakeManufacturer(retailer_data_dir), got["run_id"])
    assert consensus.list_undelivered(retailer_data_dir, NAME) == {"runs": []}


# --- planner tools -------------------------------------------------------------------------------


def _planner_tools(data_dir, fake, as_of=AS_OF):
    return {t.__name__: t for t in planner.build_tools(data_dir, URL, TOKEN, NAME, as_of=as_of, http_client=fake.client())}


def test_resend_tool_passes_the_run_consensus_settings(retailer_data_dir):
    tools = _planner_tools(retailer_data_dir, FakeManufacturer(retailer_data_dir))
    captured = {}

    async def capture(name, **kwargs):
        captured[name] = kwargs
        return {}

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(consensus, "run", lambda **kw: capture("run", **kw))
        mp.setattr(consensus, "resend", lambda **kw: capture("resend", **kw))
        asyncio.run(tools["run_consensus"]())
        asyncio.run(tools["resend_consensus"](OTHER_RUN))
    assert captured["resend"] == {**captured["run"], "run_id": OTHER_RUN}


def test_resend_tool_end_to_end(retailer_data_dir, undelivered):
    got, _, _ = undelivered
    fake = FakeManufacturer(retailer_data_dir)
    tools = _planner_tools(retailer_data_dir, fake)
    assert tools["list_undelivered_consensus"]() == consensus.list_undelivered(retailer_data_dir, NAME)
    assert [r["run_id"] for r in tools["list_undelivered_consensus"]()["runs"]] == [got["run_id"]]
    out = asyncio.run(tools["resend_consensus"](got["run_id"]))
    assert out == {"run_id": got["run_id"], "status": "sent", "reason": "ok", "delivered": True}
    assert len(fake.pushed) == 1 and FREE_TEXT not in json.dumps(out)
    assert tools["list_undelivered_consensus"]() == {"runs": []}


@pytest.mark.parametrize("bad", [None, 7, ["x"], "not-a-uuid"])
def test_resend_tool_bad_run_id_is_not_found(retailer_data_dir, undelivered, bad):
    fake = FakeManufacturer(retailer_data_dir)
    out = asyncio.run(_planner_tools(retailer_data_dir, fake)["resend_consensus"](bad))
    assert (out["status"], out["reason"], out["delivered"]) == ("refused", "not_found", None)
    assert out["run_id"] == (bad if isinstance(bad, str) else None)
    assert fake.http_requests == 0


# --- command line --------------------------------------------------------------------------------


@pytest.fixture
def cli_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _cli(args, fake=None):
    return consensus.main(args, http_client=fake.client() if fake else None)


def test_cli_resend_delivered_exits_0(cli_env, retailer_data_dir, undelivered, capsys):
    got, _, _ = undelivered
    capsys.readouterr()
    _set_env(cli_env, retailer_data_dir)
    assert _cli(["--resend", got["run_id"]], FakeManufacturer(retailer_data_dir)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"run_id": got["run_id"], "status": "sent", "reason": "ok", "delivered": True}


def test_cli_resend_undelivered_exits_1(cli_env, retailer_data_dir, undelivered, capsys):
    got, _, _ = undelivered
    capsys.readouterr()
    _set_env(cli_env, retailer_data_dir)
    fake = FakeManufacturer(retailer_data_dir, receipt=receipt_of("deny", "forecast_mismatch"))
    assert _cli(["--resend", got["run_id"]], fake) == 1
    out = json.loads(capsys.readouterr().out)
    assert (out["status"], out["reason"], out["delivered"]) == ("sent", "forecast_mismatch", False)


def test_cli_resend_refused_exits_1(cli_env, retailer_data_dir, capsys):
    _set_env(cli_env, retailer_data_dir)
    assert _cli(["--resend", OTHER_RUN], FakeManufacturer(retailer_data_dir)) == 1
    out = json.loads(capsys.readouterr().out)
    assert out == {"run_id": OTHER_RUN, "status": "refused", "reason": "not_found", "delivered": None}


def test_cli_resend_already_delivered_exits_0(cli_env, retailer_data_dir, capsys):
    got = run(retailer_data_dir, FakeManufacturer(retailer_data_dir))
    _set_env(cli_env, retailer_data_dir)
    assert _cli(["--resend", got["run_id"]], FakeManufacturer(retailer_data_dir)) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["status"], out["reason"], out["delivered"]) == ("refused", "already_delivered", True)


def test_cli_undelivered_lists_exits_0(cli_env, retailer_data_dir, undelivered, capsys):
    got, _, _ = undelivered
    capsys.readouterr()
    _set_env(cli_env, retailer_data_dir)
    fake = FakeManufacturer(retailer_data_dir)
    assert _cli(["--undelivered"], fake) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == consensus.list_undelivered(retailer_data_dir, NAME)
    assert [r["run_id"] for r in out["runs"]] == [got["run_id"]]
    assert fake.http_requests == 0


def test_cli_undelivered_empty_exits_0(cli_env, retailer_data_dir, capsys):
    _set_env(cli_env, retailer_data_dir)
    assert _cli(["--undelivered"]) == 0
    assert json.loads(capsys.readouterr().out) == {"runs": []}


@pytest.mark.parametrize(
    "args",
    [
        ["--resend"],
        ["--resend", OTHER_RUN, "--undelivered"],
        ["--undelivered", "--resend", OTHER_RUN],
        ["--resend", "--undelivered"],
        ["--undelivered", "--undelivered"],
        ["--resend", OTHER_RUN, OTHER_RUN],
        ["--bogus"],
        ["extra"],
        ["--undelivered", "extra"],
        ["-h"],
    ],
)
def test_cli_bad_arguments_exit_2(cli_env, retailer_data_dir, capsys, args):
    _set_env(cli_env, retailer_data_dir)
    fake = FakeManufacturer(retailer_data_dir)
    assert _cli(args, fake) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.count("\n") == 1
    assert fake.http_requests == 0 and saved(retailer_data_dir) == []


@pytest.mark.parametrize("args", [["--resend", OTHER_RUN], ["--undelivered"]])
@pytest.mark.parametrize("missing", ["CPFR_MANUFACTURER_URL", "CPFR_MANUFACTURER_TOKEN", "CPFR_MANUFACTURER_NAME"])
def test_cli_modes_missing_env_exit_2(cli_env, retailer_data_dir, capsys, args, missing):
    _set_env(cli_env, retailer_data_dir, skip=missing)
    assert _cli(args) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and missing in captured.err and captured.err.count("\n") == 1


@pytest.mark.parametrize("args", [["--resend", OTHER_RUN], ["--undelivered"]])
def test_cli_modes_config_errors_exit_2(cli_env, retailer_data_dir, tmp_path, capsys, args):
    _set_env(cli_env, retailer_data_dir)
    cli_env.setenv("CPFR_MANUFACTURER_NAME", "ACME FOODS")
    assert _cli(args) == 2
    assert capsys.readouterr().err.count("\n") == 1
    empty = tmp_path / "empty"
    empty.mkdir()
    _set_env(cli_env, empty)
    assert _cli(args) == 2
    assert capsys.readouterr().err.count("\n") == 1
    assert not (empty / "retailer").exists()
