"""Retailer-initiated consensus forecast with one manufacturer, per (UPC, week), chain-wide.

One run: compute the retailer forecast from own_chain_weekly (①) rows that pass the export
policy for that manufacturer (before anything is sent), ask the manufacturer for its
forecast_weekly, ask promo_plan_weekly only for flagged cells, combine by fixed rules, write
one `consensus_push` audit line, send one consensus message (a single data part), and save the
result. Numbers and sources come from this code only. An abort leaves no trace (no audit line,
no message, no file); a failed send is saved with `delivered = false`.

`resend` sends a saved undelivered run again (same run_id, numbers re-checked, one
`consensus_resend` audit line) and only flips `delivered` to true; `list_undelivered` lists those
runs without numbers.

The questions go through the planner's `ask_manufacturer` (template text, Bearer, re-checked
results, beyond-horizon rows dropped) and the message through the planner's client; both are
passed in as `ask` and `push`, so this module does not import the planner at load time.

Run as `python -m cpfr.retailer.consensus` with the planner's environment variables (no model);
`--resend RUN_ID` and `--undelivered` run the other two through the planner tools.
"""

import asyncio
import datetime as dt
import json
import math
import os
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import duckdb
import httpx
from a2a.helpers.proto_helpers import get_data_parts
from a2a.types import a2a_pb2 as pb

from cpfr.retailer import audit, policy
from cpfr.retailer.forecast import HORIZON_WEEKS, PROMO_THRESHOLD, SHARES, forecast
from cpfr.retailer.store import RetailerStore

DIFF_THRESHOLD = 0.2
KIND = "cpfr.consensus.v1"
RECEIPT_ARTIFACT = "consensus_receipt"
AUDIT_REQUEST = "consensus_push"
RESEND_AUDIT_REQUEST = "consensus_resend"
# Receipt deny reasons a resend may report; any other manufacturer string becomes not_confirmed.
DENY_REASONS = ("invalid_request", "not_own_product", "as_of_mismatch", "forecast_mismatch")
FORECAST_REQUEST = "forecast_weekly"
PLAN_REQUEST = "promo_plan_weekly"
PARAMS = {"diff_threshold": DIFF_THRESHOLD, "promo_threshold": PROMO_THRESHOLD}
REQUIRED_ENV = ("CPFR_MANUFACTURER_URL", "CPFR_MANUFACTURER_TOKEN", "CPFR_MANUFACTURER_NAME")

Ask = Callable[..., Awaitable[dict]]
Push = Callable[[dict], Awaitable[pb.Task | None]]


# --- rules ---------------------------------------------------------------------------------------


def rel_diff(r: float, m: float) -> float:
    """|m - r| / ((m + r) / 2); 0 when m + r is 0."""
    total = m + r
    return 0.0 if total == 0 else abs(m - r) / (total / 2)


def is_promo(plan_row: dict) -> bool:
    """A plan row is a meaningful promotion week when its largest share is >= PROMO_THRESHOLD."""
    shares = [plan_row[k] for k in SHARES if plan_row.get(k) is not None]
    return bool(shares) and max(shares) >= PROMO_THRESHOLD


def combine(upc: int, week: str, r: float, m: float, plan_promo: bool) -> dict:
    """One consensus cell. Flagged cells take the manufacturer's number when it plans a
    promotion there, else the retailer's; other cells take the unrounded mean."""
    diff = rel_diff(r, m)
    flagged = diff >= DIFF_THRESHOLD
    if flagged and plan_promo:
        value, source = m, "manufacturer"
    elif flagged:
        value, source = r, "retailer"
    else:
        value, source = (m + r) / 2, "average"
    return {
        "upc": upc,
        "week_end_date": week,
        "retailer_forecast": r,
        "manufacturer_forecast": m,
        "rel_diff": diff,
        "flagged": flagged,
        "consensus": value,
        "source": source,
    }


# --- procedure -----------------------------------------------------------------------------------


def _outcome(status: str, reason: str, as_of: str | None, run_id=None, delivered=None, cells=()) -> dict:
    cells = list(cells)
    return {
        "status": status,
        "reason": reason,
        "run_id": run_id,
        "as_of": as_of,
        "delivered": delivered,
        "flagged_cells": sum(c["flagged"] for c in cells),
        "cells": cells,
    }


def _retailer_forecast(data_dir, manufacturer_name: str, own_upcs, effective: dt.date):
    """Retailer forecast and evidence from ① rows released for `manufacturer_name` up to `effective`."""
    store = RetailerStore(data_dir, effective)
    products = store.products()
    if policy.decide(manufacturer_name, policy.OWN_CHAIN, {}, products) != ("allow", "ok"):
        raise ValueError(f"own_chain_weekly is not allowed for {manufacturer_name!r}")
    rows, _, _ = policy.compute(
        manufacturer_name, policy.OWN_CHAIN, {}, products, store.pos(upcs=sorted(own_upcs))
    )
    return forecast(rows, sorted(own_upcs), effective)


def _single_result(reply: dict, request: str) -> tuple[str | None, dict | None]:
    """(abort reason, None) or (None, the one allowed result) for a planner reply."""
    results = reply["results"]
    if reply["status"] != "completed" or len(results) != 1 or results[0]["request"] != request:
        return "manufacturer_failed", None
    if reply["as_of_mismatch"]:
        return "as_of_mismatch", None
    if results[0]["decision"] != "allow":
        return "manufacturer_denied", None
    return None, results[0]


def _read_receipt(task: pb.Task | None, run_id: str) -> tuple[bool, str]:
    """(delivered, reason) from the reply task to a consensus message for `run_id`.

    Delivered: a completed task with allow/ok (reason `ok`), or a failed task with
    deny/duplicate_run (`already_received`: the manufacturer stored this run before); in both
    cases exactly one receipt artifact holding exactly one data part with this run_id. A
    well-formed deny for this run_id with a reason in DENY_REASONS is reported as that reason;
    anything else is `not_confirmed`. No manufacturer text is ever returned.
    """
    if task is None:
        return False, "not_confirmed"
    receipts = [a for a in task.artifacts if a.name == RECEIPT_ARTIFACT]
    if len(receipts) != 1:
        return False, "not_confirmed"
    data = get_data_parts(receipts[0].parts)
    if len(data) != 1 or not isinstance(data[0], dict) or data[0].get("run_id") != run_id:
        return False, "not_confirmed"
    decision, reason = data[0].get("decision"), data[0].get("reason")
    state = task.status.state
    if state == pb.TaskState.TASK_STATE_COMPLETED and (decision, reason) == ("allow", "ok"):
        return True, "ok"
    if state == pb.TaskState.TASK_STATE_FAILED and (decision, reason) == ("deny", "duplicate_run"):
        return True, "already_received"
    if decision == "deny" and isinstance(reason, str) and reason in DENY_REASONS:
        return False, reason
    return False, "not_confirmed"


def _folder(data_dir) -> Path:
    return Path(data_dir) / "retailer" / "consensus"


def _save(data_dir, record: dict) -> Path:
    """Write <data_dir>/retailer/consensus/<run_id>.json; never overwrites, never creates retailer/."""
    folder = _folder(data_dir)
    folder.mkdir(exist_ok=True)
    path = folder / f"{record['run_id']}.json"
    with open(path, "x", encoding="utf-8") as fh:
        json.dump(record, fh, ensure_ascii=False, indent=2)
    return path


async def run(
    *,
    data_dir: Path | str,
    manufacturer_name: str,
    own_upcs: set[int],
    configured: dt.date | None,
    effective: dt.date,
    ask: Ask,
    push: Push,
) -> dict:
    """One consensus run. `configured` is the set as-of week (reported), `effective` the rule one.

    `ask(request, upcs, start, end)` is the planner's ask_manufacturer; `push(payload)` sends one
    data part and returns the reply task (it may raise). Raises if the audit line cannot be written.
    """
    as_of = configured.isoformat() if configured else None
    upcs = sorted(own_upcs)
    weeks = [(effective + dt.timedelta(days=7 * k)).isoformat() for k in range(1, HORIZON_WEEKS + 1)]

    # 1. Retailer forecast before anything is sent.
    frame, evidence = _retailer_forecast(data_dir, manufacturer_name, own_upcs, effective)
    r = {(int(row.upc), row.week_end_date.strftime("%Y-%m-%d")): float(row.retailer_forecast) for row in frame.itertuples()}
    if set(r) != {(u, w) for u in upcs for w in weeks}:
        return _outcome("aborted", "incomplete_forecast", as_of)

    # 2. Manufacturer forecast.
    reason, result = _single_result(await ask(request=FORECAST_REQUEST), FORECAST_REQUEST)
    if reason:
        return _outcome("aborted", reason, as_of)
    rows = result["rows"]
    if any(row["upc"] not in own_upcs for row in rows):
        return _outcome("aborted", "recipient_mismatch", as_of)
    m = {(row["upc"], row["week_end_date"]): float(row["forecast_units"]) for row in rows}
    if len(rows) != len(r) or set(m) != set(r):
        return _outcome("aborted", "incomplete_forecast", as_of)

    # 3. Promotion plan for flagged cells only.
    keys = [(u, w) for u in upcs for w in weeks]
    flagged = [k for k in keys if rel_diff(r[k], m[k]) >= DIFF_THRESHOLD]
    promo = set()
    if flagged:
        plan_upcs = sorted({u for u, _ in flagged})
        plan_weeks = sorted(w for _, w in flagged)
        reply = await ask(request=PLAN_REQUEST, upcs=plan_upcs, start=plan_weeks[0], end=plan_weeks[-1])
        reason, result = _single_result(reply, PLAN_REQUEST)
        if reason:
            return _outcome("aborted", reason, as_of)
        if any(row["upc"] not in plan_upcs for row in result["rows"]):
            return _outcome("aborted", "recipient_mismatch", as_of)
        promo = {(row["upc"], row["week_end_date"]) for row in result["rows"] if is_promo(row)}

    # 4. Combine.
    cells = [combine(u, w, r[(u, w)], m[(u, w)], (u, w) in promo) for u, w in keys]

    # 5. Audit first (raises on failure), then send.
    audit.record(
        data_dir,
        requester=manufacturer_name,
        as_of=as_of,
        request=AUDIT_REQUEST,
        params={"upcs": upcs, "category": None, "start": weeks[0], "end": weeks[-1]},
        decision="allow",
        reason="ok",
        rows=len(cells),
        suppressed_cells=None,
        suppressed_weeks=None,
    )
    run_id = str(uuid.uuid4())
    created_at = dt.datetime.now(dt.UTC).isoformat()
    message = {
        "kind": KIND,
        "run_id": run_id,
        "as_of": as_of,
        "created_at": created_at,
        "params": dict(PARAMS),
        "cells": cells,
        "retailer_evidence": evidence,
    }
    try:
        delivered, _ = _read_receipt(await push(message), run_id)
    except Exception:  # transport errors, 401, JSON-RPC errors: not delivered
        delivered = False

    # 6. Save.
    _save(
        data_dir,
        {
            "run_id": run_id,
            "as_of": as_of,
            "created_at": created_at,
            "manufacturer": manufacturer_name,
            "params": dict(PARAMS),
            "delivered": delivered,
            "cells": cells,
        },
    )
    return _outcome("completed", "ok", as_of, run_id=run_id, delivered=delivered, cells=cells)


# --- resend --------------------------------------------------------------------------------------


def _is_run_id(value) -> bool:
    """True only for a lowercase canonical UUID string (so it is safe as a file name)."""
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _mark_delivered(path: Path, record: dict) -> None:
    """Rewrite the record with delivered = true via a temp file in the same folder + os.replace."""
    record = {**record, "delivered": True}  # same key order, every other value untouched
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


async def resend(
    *,
    data_dir: Path | str,
    manufacturer_name: str,
    own_upcs: set[int],
    configured: dt.date | None,
    effective: dt.date,
    run_id,
    ask: Ask,
    push: Push,
) -> dict:
    """Send a saved, undelivered run again; `ask`/`push` are the same as for `run`.

    Checks in order (the first failing one refuses: nothing sent, no audit line, record
    unchanged): the record exists, is for this manufacturer, is undelivered, has the set as-of
    week, the retailer forecast recomputed now still matches its cells, and the manufacturer
    answers forecast_weekly with its own products only. Then one `consensus_resend` audit line
    (raises if it cannot be written), the same message as the first send (evidence recomputed),
    and on delivery only `delivered` flips to true. Not a new run: no new run_id, record or
    `consensus_push` line.
    """

    def refused(reason: str, delivered: bool | None = False) -> dict:
        shown = run_id if isinstance(run_id, str) else None
        return {"run_id": shown, "status": "refused", "reason": reason, "delivered": delivered}

    # 1-4. The saved record.
    if not _is_run_id(run_id):
        return refused("not_found", None)
    path = _folder(data_dir) / f"{run_id}.json"
    if not path.is_file():
        return refused("not_found", None)
    record = json.loads(path.read_text(encoding="utf-8"))
    if record["manufacturer"] != manufacturer_name:
        return refused("manufacturer_mismatch")
    if record["delivered"] is True:
        return refused("already_delivered", True)
    as_of = configured.isoformat() if configured else None
    if record["as_of"] != as_of:
        return refused("as_of_changed")

    # 5. The retailer forecast recomputed now must equal the saved cells.
    frame, evidence = _retailer_forecast(data_dir, manufacturer_name, own_upcs, effective)
    r = {(int(row.upc), row.week_end_date.strftime("%Y-%m-%d")): float(row.retailer_forecast) for row in frame.itertuples()}
    cells = record["cells"]
    saved_r = {(c["upc"], c["week_end_date"]): c["retailer_forecast"] for c in cells}
    if len(saved_r) != len(cells) or set(saved_r) != set(r):
        return refused("forecast_changed")
    if not all(math.isclose(r[k], saved_r[k], rel_tol=1e-9, abs_tol=0.0) for k in r):
        return refused("forecast_changed")

    # 6-8. Recipient check: only that the answer is the manufacturer's own products.
    reply = await ask(request=FORECAST_REQUEST)
    results = reply["results"]
    if reply["status"] != "completed" or len(results) != 1 or results[0]["request"] != FORECAST_REQUEST:
        return refused("manufacturer_failed")
    if results[0]["decision"] != "allow":
        return refused("manufacturer_denied")
    rows = results[0]["rows"]
    if not rows or any(row["upc"] not in own_upcs for row in rows):
        return refused("recipient_mismatch")

    # 9. Audit first (raises on failure), then send.
    weeks = [(effective + dt.timedelta(days=7 * k)).isoformat() for k in range(1, HORIZON_WEEKS + 1)]
    audit.record(
        data_dir,
        requester=manufacturer_name,
        as_of=as_of,
        request=RESEND_AUDIT_REQUEST,
        params={"upcs": sorted(own_upcs), "category": None, "start": weeks[0], "end": weeks[-1]},
        decision="allow",
        reason="ok",
        rows=len(cells),
        suppressed_cells=None,
        suppressed_weeks=None,
    )

    # 10. The first message again, with the evidence recomputed in 5.
    message = {
        "kind": KIND,
        "run_id": record["run_id"],
        "as_of": record["as_of"],
        "created_at": record["created_at"],
        "params": record["params"],
        "cells": cells,
        "retailer_evidence": evidence,
    }
    try:
        delivered, reason = _read_receipt(await push(message), record["run_id"])
    except Exception:  # transport errors, 401, JSON-RPC errors: not delivered
        delivered, reason = False, "not_confirmed"

    # 11. Only delivered false -> true.
    if delivered:
        _mark_delivered(path, record)
    return {"run_id": run_id, "status": "sent", "reason": reason, "delivered": delivered}


def list_undelivered(data_dir: Path | str, manufacturer_name: str) -> dict:
    """Saved runs for `manufacturer_name` not yet delivered, oldest first; no cells or numbers."""
    folder = _folder(data_dir)
    runs = []
    if folder.is_dir():
        for path in folder.glob("*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            if record["manufacturer"] == manufacturer_name and record["delivered"] is False:
                runs.append({"run_id": record["run_id"], "as_of": record["as_of"], "created_at": record["created_at"]})
    runs.sort(key=lambda r: (r["created_at"], r["run_id"]))
    return {"runs": runs}


# --- command line --------------------------------------------------------------------------------


def _parse_args(argv: list[str]) -> tuple[str, str | None]:
    """(mode, run_id) from the arguments; raises ValueError with a one-line message otherwise."""
    if not argv:
        return "run", None
    if argv == ["--undelivered"]:
        return "undelivered", None
    if "--resend" in argv and "--undelivered" in argv:
        raise ValueError("--resend and --undelivered cannot be used together")
    if argv[0] == "--resend":
        if len(argv) == 1 or argv[1].startswith("-"):
            raise ValueError("--resend needs a run_id")
        if len(argv) == 2:
            return "resend", argv[1]
    raise ValueError(f"unknown arguments: {' '.join(argv)} (use no argument, --resend RUN_ID or --undelivered)")


def main(argv: list[str] | None = None, http_client: httpx.AsyncClient | None = None) -> int:
    """Run from the planner's environment variables and print the result JSON.

    No argument: one consensus run; exit 0 when completed (delivered or not), 1 when aborted.
    `--resend RUN_ID`: send that saved run again; exit 0 when the run ends delivered (including
    already_delivered), else 1. `--undelivered`: list undelivered runs; exit 0. Exit 2 on a bad
    argument or a configuration error. `argv` excludes the program name (None means no
    argument); `http_client` is injectable (tests).
    """
    from cpfr.retailer import planner  # planner imports this module, so load it only here

    try:
        mode, run_id = _parse_args(list(argv or []))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    values = {name: os.environ.get(name) for name in REQUIRED_ENV}
    for name, value in values.items():
        if not value:
            print(f"{name} must be set (see docs/operations.md)", file=sys.stderr)
            return 2
    try:
        tools = planner.build_tools(
            os.environ.get("CPFR_DATA_DIR", "data"),
            values["CPFR_MANUFACTURER_URL"],
            values["CPFR_MANUFACTURER_TOKEN"],
            values["CPFR_MANUFACTURER_NAME"],
            as_of=os.environ.get("CPFR_AS_OF") or None,
            http_client=http_client,
        )
    except (ValueError, duckdb.Error) as exc:
        print(f"configuration error: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
    tools = {t.__name__: t for t in tools}
    if mode == "undelivered":
        print(json.dumps(tools["list_undelivered_consensus"](), ensure_ascii=False))
        return 0
    if mode == "resend":
        result = asyncio.run(tools["resend_consensus"](run_id))
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["delivered"] is True else 1
    result = asyncio.run(tools["run_consensus"]())
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
