"""Retailer-initiated consensus forecast with one manufacturer, per (UPC, week), chain-wide.

One run: compute the retailer forecast from own_chain_weekly (①) rows that pass the export
policy for that manufacturer (before anything is sent), ask the manufacturer for its
forecast_weekly, ask promo_plan_weekly only for flagged cells, combine by fixed rules, write
one `consensus_push` audit line, send one consensus message (a single data part), and save the
result. Numbers and sources come from this code only. An abort leaves no trace (no audit line,
no message, no file); a failed send is saved with `delivered = false`.

The questions go through the planner's `ask_manufacturer` (template text, Bearer, re-checked
results, beyond-horizon rows dropped) and the message through the planner's client; both are
passed in as `ask` and `push`, so this module does not import the planner at load time.

Run as `python -m cpfr.retailer.consensus` with the planner's environment variables (no model).
"""

import asyncio
import datetime as dt
import json
import os
import sys
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import duckdb
import httpx
from a2a.helpers.proto_helpers import get_data_parts
from a2a.types import a2a_pb2 as pb

from cpfr.retailer import audit, policy
from cpfr.retailer.forecast import HORIZON_WEEKS, PROMO_THRESHOLD, forecast
from cpfr.retailer.store import RetailerStore

DIFF_THRESHOLD = 0.2
KIND = "cpfr.consensus.v1"
RECEIPT_ARTIFACT = "consensus_receipt"
AUDIT_REQUEST = "consensus_push"
FORECAST_REQUEST = "forecast_weekly"
PLAN_REQUEST = "promo_plan_weekly"
PLAN_SHARES = ("feature_share", "display_share", "tpr_share")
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
    shares = [plan_row[k] for k in PLAN_SHARES if plan_row.get(k) is not None]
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


def _delivered(task: pb.Task | None, run_id: str) -> bool:
    """True only for a completed task with one receipt holding one allow/ok data part for `run_id`."""
    if task is None or task.status.state != pb.TaskState.TASK_STATE_COMPLETED:
        return False
    receipts = [a for a in task.artifacts if a.name == RECEIPT_ARTIFACT]
    if len(receipts) != 1:
        return False
    data = get_data_parts(receipts[0].parts)
    if len(data) != 1 or not isinstance(data[0], dict):
        return False
    receipt = data[0]
    return receipt.get("run_id") == run_id and receipt.get("decision") == "allow" and receipt.get("reason") == "ok"


def _save(data_dir, record: dict) -> Path:
    """Write <data_dir>/retailer/consensus/<run_id>.json; never overwrites, never creates retailer/."""
    folder = Path(data_dir) / "retailer" / "consensus"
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
        delivered = _delivered(await push(message), run_id)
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


# --- command line --------------------------------------------------------------------------------


def main(http_client: httpx.AsyncClient | None = None) -> int:
    """Run once from the planner's environment variables; print the result JSON.

    Exit 0 when completed (delivered or not), 1 when aborted, 2 on a configuration error.
    `http_client` is injectable (tests).
    """
    from cpfr.retailer import planner  # planner imports this module, so load it only here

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
    result = asyncio.run({t.__name__: t for t in tools}["run_consensus"]())
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
