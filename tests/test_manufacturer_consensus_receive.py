"""Manufacturer A2A server: the consensus receive path (retailer -> manufacturer).

A message whose only part is a `cpfr.consensus.v1` data part is checked by code, stored under
<data_dir>/manufacturer/consensus/<run_id>.json and audited as `consensus_receive`. The model is
never called on this path. The app is reached through httpx.ASGITransport, as in
test_manufacturer_server.py, whose synthetic store fixture is reused.
"""

import asyncio
import copy
import datetime as dt
import json
import shutil
import uuid

import pytest
from a2a.server.agent_execution import RequestContext
from a2a.server.context import ServerCallContext
from a2a.types import a2a_pb2 as pb
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from fakes import ScriptedLlm
from google.protobuf.json_format import MessageToDict, ParseDict
from test_manufacturer_server import AS_OF, TOKENS, Client, _audit, _run, data_dir  # noqa: F401

from cpfr.manufacturer import forecast, server
from cpfr.manufacturer.store import ManufacturerStore

OWN = [1001, 1002]
EFFECTIVE = dt.date.fromisoformat(AS_OF)
WEEKS = [(EFFECTIVE + dt.timedelta(days=7 * k)).isoformat() for k in range(1, 14)]


@pytest.fixture
def model():
    return ScriptedLlm()


@pytest.fixture
def app(data_dir, model):
    return server.create_app(data_dir, as_of=AS_OF, model=model, tokens=TOKENS)


def _message(data_dir, as_of=AS_OF, effective=EFFECTIVE):
    """A valid consensus message built from the same forecast function on the synthetic store."""
    store = ManufacturerStore(data_dir, as_of)
    frame = forecast.forecast(store.shipments(), store.promo_plan(), OWN, effective)
    cells = []
    for row in frame.itertuples():
        mf = float(row.forecast_units)
        rf = mf * 1.1
        cells.append({
            "upc": int(row.upc), "week_end_date": row.week_end_date.date().isoformat(),
            "retailer_forecast": rf, "manufacturer_forecast": mf,
            "rel_diff": abs(rf - mf) / max(rf, mf), "flagged": False,
            "consensus": (rf + mf) / 2, "source": "average",
        })
    return {
        "kind": server.CONSENSUS_KIND,
        "run_id": str(uuid.uuid4()),
        "as_of": as_of,
        "created_at": dt.datetime.now(dt.UTC).isoformat(),
        "params": {"diff_threshold": 0.2, "promo_threshold": 0.5},
        "cells": cells,
        "retailer_evidence": [
            {"upc": 1001, "baseline_units": 40.5, "weeks": [{"week_end_date": AS_OF, "units": 41}]},
        ],
    }


def _send(app, parts, task_id=None):
    async def body():
        async with Client(app) as c:
            return await c.task(None, extra_parts=parts, task_id=task_id)

    return _run(body)


def _receipt(task):
    artifacts = task.get("artifacts", [])
    assert [a["name"] for a in artifacts] == ["consensus_receipt"]
    [part] = artifacts[0]["parts"]
    return part["data"]


def _saved(data_dir):
    folder = data_dir / "manufacturer" / "consensus"
    return sorted(folder.glob("*.json")) if folder.exists() else []


def _line(data_dir):
    [line] = _audit(data_dir)
    assert line["request"] == "consensus_receive"
    assert line["requester"] == "GROCER"
    assert line["as_of"] == AS_OF
    return line


def _denied(app, model, data_dir, msg, reason, run_id="same"):
    task = _send(app, [{"data": msg}])
    assert task["status"]["state"] == "TASK_STATE_FAILED"
    receipt = _receipt(task)
    expected_run = msg.get("run_id") if run_id == "same" else run_id
    assert receipt == {"run_id": expected_run, "decision": "deny", "reason": reason}
    line = _line(data_dir)
    assert (line["decision"], line["reason"]) == ("deny", reason)
    assert model.requests == []
    return line


# --- success ---------------------------------------------------------------------------------


def test_valid_message_is_stored_audited_and_receipted(app, model, data_dir):
    msg = _message(data_dir)
    task = _send(app, [{"data": msg}])
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert _receipt(task) == {"run_id": msg["run_id"], "decision": "allow", "reason": "ok"}
    assert "policy_results" not in json.dumps(task.get("artifacts"))
    [path] = _saved(data_dir)
    assert path.name == f"{msg['run_id']}.json"
    saved = json.loads(path.read_text())
    received_at = saved.pop("received_at")
    assert dt.datetime.fromisoformat(received_at).utcoffset() == dt.timedelta(0)
    assert saved == msg
    # ints stay ints in the stored file
    assert isinstance(saved["cells"][0]["upc"], int)
    assert isinstance(saved["retailer_evidence"][0]["weeks"][0]["units"], int)
    line = _line(data_dir)
    assert (line["decision"], line["reason"], line["rows"]) == ("allow", "ok", 26)
    assert line["params"] == {"upcs": OWN, "start": WEEKS[0], "end": WEEKS[-1]}
    assert model.requests == []
    # no numeric values reach the audit log
    text = (data_dir / "manufacturer" / "audit.jsonl").read_text()
    assert str(msg["cells"][0]["retailer_forecast"]) not in text
    assert "40.5" not in text and msg["run_id"] not in text


def test_as_of_unset_uses_last_shipment_week(data_dir, model):
    app = server.create_app(data_dir, model=model, tokens=TOKENS)
    effective = ManufacturerStore(data_dir).last_week
    msg = _message(data_dir, as_of=None, effective=effective)
    task = _send(app, [{"data": msg}])
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    [line] = _audit(data_dir)
    assert line["as_of"] is None and line["decision"] == "allow"


def test_each_run_gets_its_own_file(app, data_dir):
    first, second = _message(data_dir), _message(data_dir)

    async def body():
        async with Client(app) as c:
            return [await c.task(None, extra_parts=[{"data": m}]) for m in (first, second)]

    assert [t["status"]["state"] for t in _run(body)] == ["TASK_STATE_COMPLETED"] * 2
    assert [p.stem for p in _saved(data_dir)] == sorted([first["run_id"], second["run_id"]])


# --- format checks ---------------------------------------------------------------------------


def _mutations():
    def extra(path):
        def f(m):
            target = m
            for k in path:
                target = target[k]
            target["extra"] = 1
        return f

    def set_(path, value):
        def f(m):
            target = m
            for k in path[:-1]:
                target = target[k]
            target[path[-1]] = value
        return f

    def drop(path):
        def f(m):
            target = m
            for k in path[:-1]:
                target = target[k]
            del target[path[-1]]
        return f

    return {
        "extra-top": extra([]),
        "extra-params": extra(["params"]),
        "extra-cell": extra(["cells", 0]),
        "extra-evidence": extra(["retailer_evidence", 0]),
        "extra-evidence-week": extra(["retailer_evidence", 0, "weeks", 0]),
        "missing-top": drop(["created_at"]),
        "missing-cell": drop(["cells", 3, "source"]),
        "cells-not-list": set_(["cells"], {"a": 1}),
        "upc-string": set_(["cells", 0, "upc"], "1001"),
        "upc-fraction": set_(["cells", 0, "upc"], 1001.5),
        "upc-bool": set_(["retailer_evidence", 0, "upc"], True),
        "units-fraction": set_(["retailer_evidence", 0, "weeks", 0, "units"], 2.5),
        "units-negative": set_(["retailer_evidence", 0, "weeks", 0, "units"], -1),
        "number-bool": set_(["cells", 0, "retailer_forecast"], True),
        "number-string": set_(["cells", 0, "consensus"], "12"),
        "number-negative": set_(["cells", 0, "rel_diff"], -0.1),
        "number-null": set_(["cells", 0, "retailer_forecast"], None),
        "flagged-int": set_(["cells", 0, "flagged"], 0),
        "source-unknown": set_(["cells", 0, "source"], "mean"),
        "bad-date": set_(["cells", 0, "week_end_date"], "2011/02/02"),
        "bad-evidence-date": set_(["retailer_evidence", 0, "weeks", 0, "week_end_date"], "yesterday"),
        "bad-as-of": set_(["as_of"], "26-01-2011"),
        "bad-created-at": set_(["created_at"], "now"),
        "params-zero": set_(["params", "diff_threshold"], 0),
        "params-above-one": set_(["params", "promo_threshold"], 1.5),
        "params-bool": set_(["params", "promo_threshold"], True),
        "evidence-not-list": set_(["retailer_evidence"], None),
    }


MUTATIONS = _mutations()


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_malformed_message_is_invalid_request(app, model, data_dir, name):
    msg = _message(data_dir)
    MUTATIONS[name](msg)
    line = _denied(app, model, data_dir, msg, "invalid_request")
    assert line["rows"] == 0
    assert _saved(data_dir) == []


@pytest.mark.parametrize("run_id", ["not-a-uuid", 12, None, "{" + str(uuid.uuid4()) + "}", "../../escape"])
def test_bad_run_id_is_invalid_request_with_null_receipt_run_id(app, model, data_dir, run_id):
    msg = _message(data_dir)
    msg["run_id"] = run_id
    _denied(app, model, data_dir, msg, "invalid_request", run_id=None)
    assert _saved(data_dir) == []
    assert not (data_dir / "escape.json").exists()


def test_unreadable_cells_are_audited_as_far_as_readable(app, model, data_dir):
    msg = _message(data_dir)
    msg["cells"][0]["upc"] = "x"
    msg["cells"][1]["week_end_date"] = None
    line = _denied(app, model, data_dir, msg, "invalid_request")
    assert line["params"] == {"upcs": OWN, "start": WEEKS[0], "end": WEEKS[-1]}
    assert line["rows"] == 0


def test_cells_not_a_list_audit_nulls(app, model, data_dir):
    msg = _message(data_dir)
    msg["cells"] = "all"
    line = _denied(app, model, data_dir, msg, "invalid_request")
    assert line["params"] == {"upcs": None, "start": None, "end": None}


def test_no_readable_cell_audits_nulls(app, model, data_dir):
    msg = _message(data_dir)
    msg["cells"] = [{"upc": "x", "week_end_date": None}]
    line = _denied(app, model, data_dir, msg, "invalid_request")
    assert line["params"] == {"upcs": None, "start": None, "end": None}
    assert line["rows"] == 0


# --- ownership, as-of, cell set, forecast, duplicate --------------------------------------


def test_other_upc_in_cells_is_not_own_product(app, model, data_dir):
    msg = _message(data_dir)
    msg["cells"][0]["upc"] = 2001
    line = _denied(app, model, data_dir, msg, "not_own_product")
    assert line["params"]["upcs"] == [1001, 1002, 2001]
    assert line["rows"] == 26


def test_other_upc_in_evidence_is_not_own_product(app, model, data_dir):
    msg = _message(data_dir)
    msg["retailer_evidence"][0]["upc"] = 2001
    _denied(app, model, data_dir, msg, "not_own_product")


@pytest.mark.parametrize("as_of", [None, "2011-01-19"])
def test_as_of_mismatch(app, model, data_dir, as_of):
    msg = _message(data_dir)
    msg["as_of"] = as_of
    _denied(app, model, data_dir, msg, "as_of_mismatch")


def test_as_of_mismatch_when_server_as_of_is_unset(data_dir, model):
    app = server.create_app(data_dir, model=model, tokens=TOKENS)
    msg = _message(data_dir)
    task = _send(app, [{"data": msg}])
    assert _receipt(task)["reason"] == "as_of_mismatch"
    [line] = _audit(data_dir)
    assert line["as_of"] is None and line["reason"] == "as_of_mismatch"


@pytest.mark.parametrize("change", ["drop", "duplicate", "shift", "extra-week"])
def test_incomplete_cell_set_is_invalid_request(app, model, data_dir, change):
    msg = _message(data_dir)
    cells = msg["cells"]
    if change == "drop":
        cells.pop()
    elif change == "duplicate":
        cells[-1] = copy.deepcopy(cells[0])
    elif change == "shift":
        cells[0]["week_end_date"] = AS_OF
    else:
        extra = copy.deepcopy(cells[-1])
        extra["week_end_date"] = (dt.date.fromisoformat(WEEKS[-1]) + dt.timedelta(days=7)).isoformat()
        cells.append(extra)
    _denied(app, model, data_dir, msg, "invalid_request")
    assert _saved(data_dir) == []


def test_forecast_mismatch(app, model, data_dir):
    msg = _message(data_dir)
    msg["cells"][5]["manufacturer_forecast"] *= 1.001
    _denied(app, model, data_dir, msg, "forecast_mismatch")
    assert _saved(data_dir) == []


def test_duplicate_run_is_denied_and_not_overwritten(app, model, data_dir):
    msg = _message(data_dir)

    async def body():
        async with Client(app) as c:
            return [await c.task(None, extra_parts=[{"data": msg}]) for _ in range(2)]

    first, second = _run(body)
    assert first["status"]["state"] == "TASK_STATE_COMPLETED"
    before = _saved(data_dir)[0].read_text()
    assert second["status"]["state"] == "TASK_STATE_FAILED"
    assert _receipt(second) == {"run_id": msg["run_id"], "decision": "deny", "reason": "duplicate_run"}
    assert [(l["decision"], l["reason"]) for l in _audit(data_dir)] == [("allow", "ok"), ("deny", "duplicate_run")]
    assert _saved(data_dir)[0].read_text() == before
    assert model.requests == []


def _resend_after_stored(app, data_dir, break_):
    """Store one valid run, then send a copy with the same run_id broken by `break_`."""
    msg = _message(data_dir)
    again = copy.deepcopy(msg)
    break_(again)

    async def body():
        async with Client(app) as c:
            return [await c.task(None, extra_parts=[{"data": m}]) for m in (msg, again)]

    first, second = _run(body)
    assert first["status"]["state"] == "TASK_STATE_COMPLETED"
    return msg, second


def _break_other_upc(m):
    m["cells"][0]["upc"] = 2001


def _break_as_of(m):
    m["as_of"] = "2011-01-19"


def _break_cell_set(m):
    m["cells"].pop()


def _break_forecast(m):
    m["cells"][5]["manufacturer_forecast"] *= 1.001


@pytest.mark.parametrize("break_", [_break_other_upc, _break_as_of, _break_cell_set, _break_forecast],
                         ids=["not_own_product", "as_of_mismatch", "cell_set", "forecast_mismatch"])
def test_duplicate_run_is_judged_before_content_checks(app, model, data_dir, break_):
    msg, second = _resend_after_stored(app, data_dir, break_)
    [path] = _saved(data_dir)
    before = path.read_bytes()
    assert second["status"]["state"] == "TASK_STATE_FAILED"
    assert _receipt(second) == {"run_id": msg["run_id"], "decision": "deny", "reason": "duplicate_run"}
    assert [(l["decision"], l["reason"]) for l in _audit(data_dir)] == [("allow", "ok"), ("deny", "duplicate_run")]
    assert path.read_bytes() == before
    assert json.loads(before)["cells"] == msg["cells"]
    assert model.requests == []


def test_malformed_message_reusing_stored_run_id_is_invalid_request(app, model, data_dir):
    msg, second = _resend_after_stored(app, data_dir, MUTATIONS["extra-top"])
    [path] = _saved(data_dir)
    assert _receipt(second) == {"run_id": msg["run_id"], "decision": "deny", "reason": "invalid_request"}
    assert [(l["decision"], l["reason"]) for l in _audit(data_dir)] == [("allow", "ok"), ("deny", "invalid_request")]
    assert json.loads(path.read_text())["cells"] == msg["cells"]
    assert model.requests == []


# --- routing ---------------------------------------------------------------------------------


@pytest.mark.parametrize("extra", [{"text": "please store"}, {"data": {"note": 1}}])
def test_consensus_mixed_with_other_parts_fails_without_model(app, model, data_dir, extra):
    msg = _message(data_dir)
    task = _send(app, [{"data": msg}, extra])
    assert task["status"]["state"] == "TASK_STATE_FAILED"
    assert _receipt(task) == {"run_id": None, "decision": "deny", "reason": "invalid_request"}
    line = _line(data_dir)
    assert (line["decision"], line["reason"], line["rows"]) == ("deny", "invalid_request", 26)  # cells are readable
    assert model.requests == []
    assert _saved(data_dir) == []


def test_two_consensus_parts_fail(app, model, data_dir):
    msg = _message(data_dir)
    task = _send(app, [{"data": msg}, {"data": _message(data_dir)}])
    assert _receipt(task) == {"run_id": None, "decision": "deny", "reason": "invalid_request"}
    assert model.requests == []
    assert _saved(data_dir) == []


class _Events:
    def __init__(self):
        self.events = []

    async def enqueue_event(self, event):
        self.events.append(event)


def test_follow_up_with_consensus_part_fails_with_receipt(app, model, data_dir):
    # The SDK only hands a follow-up to the executor for a task that is still open, which never
    # stays open here, so the executor is driven directly.
    executor = app.state.request_handler.agent_executor
    msg = _message(data_dir)
    message = pb.Message(message_id="m2", role=pb.Role.ROLE_USER, task_id="t1", context_id="c1",
                         parts=[pb.Part(data=ParseDict(msg, pb.Part().data))])
    task = pb.Task(id="t1", context_id="c1", status=pb.TaskStatus(state=pb.TaskState.TASK_STATE_WORKING))
    context = RequestContext(ServerCallContext(), pb.SendMessageRequest(message=message), task_id="t1",
                             context_id="c1", task=task)
    events = _Events()
    asyncio.run(executor.execute(context, events))
    [artifact] = [e.artifact for e in events.events if isinstance(e, pb.TaskArtifactUpdateEvent)]
    assert artifact.name == "consensus_receipt"
    [part] = artifact.parts
    assert MessageToDict(part.data) == {"run_id": None, "decision": "deny", "reason": "invalid_request"}
    final = [e for e in events.events if isinstance(e, pb.TaskStatusUpdateEvent)][-1]
    assert final.status.state == pb.TaskState.TASK_STATE_FAILED
    line = _line(data_dir)
    assert (line["decision"], line["reason"]) == ("deny", "invalid_request")
    assert model.requests == []
    assert _saved(data_dir) == []


def test_other_kind_data_part_is_not_the_receive_path(app, model, data_dir):
    task = _send(app, [{"data": {"kind": "cpfr.other.v1"}}])
    assert task["status"]["state"] == "TASK_STATE_FAILED"
    assert [a["name"] for a in task["artifacts"]] == ["policy_results"]
    assert _audit(data_dir) == []


def test_missing_manufacturer_dir_fails_and_creates_nothing(app, model, data_dir):
    msg = _message(data_dir)
    shutil.rmtree(data_dir / "manufacturer")
    task = _send(app, [{"data": msg}])
    assert task["status"]["state"] == "TASK_STATE_FAILED"
    assert "allow" not in json.dumps(task)
    assert not (data_dir / "manufacturer").exists()
    assert model.requests == []


def test_audit_failure_does_not_report_allow(app, model, data_dir, monkeypatch):
    msg = _message(data_dir)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(server.audit, "record", boom)
    task = _send(app, [{"data": msg}])
    assert task["status"]["state"] == "TASK_STATE_FAILED"
    assert "allow" not in json.dumps(task)
    assert _saved(data_dir) == []


def test_card_lists_forecast_weekly(app):
    async def body():
        async with Client(app) as c:
            return (await c.http.get(AGENT_CARD_WELL_KNOWN_PATH)).json()

    card = _run(body)
    assert "forecast_weekly" in {s["id"] for s in card["skills"]}
