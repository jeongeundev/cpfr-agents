"""LLM-facing tools of the retailer agent, bound to one requester, as-of week and data dir.

Every request tool runs: policy decision -> (allow only) POS query and suppression ->
audit record -> return. Denied or approval-pending requests never query POS. The audit
line is written before anything is returned; if it cannot be written the tool raises.
The requester is fixed here, so no tool argument can change who is asking.

Tools are built once per requester, but approval records and per-turn results belong to
one A2A task. The server enters `task_context(task_id)` around each task's run; tools read
it at call time from a ContextVar. ADK 2.10 runs sync tools either inline or in a worker
thread under `contextvars.copy_context()`, so the value reaches the tool, and the collected
list is the same object the server holds. Without a context (direct `adk run`), a
store-level request only returns needs_approval and creates no record.

`release_approved` releases one owner-approved store-level request (see its docstring).
"""

import contextlib
import contextvars
import datetime as dt
import json
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from cpfr.retailer import approvals, audit, policy
from cpfr.retailer.store import RetailerStore

PRODUCT_COLUMNS = ["upc", "description", "category", "sub_category", "product_size"]


@dataclass(frozen=True)
class _TaskContext:
    task_id: str
    results: list[dict]


_TASK: contextvars.ContextVar[_TaskContext | None] = contextvars.ContextVar("cpfr_retailer_task", default=None)


@contextlib.contextmanager
def task_context(task_id: str) -> Iterator[list[dict]]:
    """Bind tool calls in this context to one A2A task; yields the list collecting results.

    Inside it, a store-level request that needs approval creates a pending approval record
    carrying `task_id`, and each request tool appends
    {request, params, decision, reason, rows, suppressed_cells, suppressed_weeks, approval_id}
    to the yielded list after its audit line is written. list_own_products is not collected.
    """
    ctx = _TaskContext(task_id, [])
    token = _TASK.set(ctx)
    try:
        yield ctx.results
    finally:
        _TASK.reset(token)


def _plain(value):
    """A JSON-safe Python value: dates as YYYY-MM-DD, NaN/NA as None, numpy scalars unboxed."""
    if isinstance(value, (pd.Timestamp, dt.date)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def _records(df: pd.DataFrame) -> list[dict]:
    return [{k: _plain(v) for k, v in rec.items()} for rec in df.to_dict("records")]


def _jsonable(params: dict) -> dict:
    """Params as received; a value JSON cannot encode is stored as its repr (audit only)."""
    out = {}
    for key, value in params.items():
        try:
            json.dumps(value)
            out[key] = value
        except (TypeError, ValueError):
            out[key] = repr(value)
    return out


def _item_params(params: dict) -> dict:
    """Params in the result-table shape: every audit param key, absent ones as None."""
    return {k: params.get(k) for k in audit.PARAM_KEYS}


def build_tools(requester: str, data_dir: Path | str, as_of: dt.date | str | None = None) -> list[Callable]:
    """The five tools for an agent answering `requester`, seeing weeks up to `as_of` (inclusive)."""
    retailer = RetailerStore(data_dir, as_of)
    as_of_date = retailer.as_of
    as_of_text = as_of_date.isoformat() if as_of_date else None

    def _request(kind: str, params: dict) -> dict:
        task = _TASK.get()
        products = retailer.products()
        decision, reason = policy.decide(requester, kind, params, products)
        rows, cells, weeks, approval_id = [], None, None, None
        if decision == "allow":
            rows, cells, weeks = _allowed(kind, params, products)
        received = _jsonable(params)
        if decision == "needs_approval" and task is not None:
            # The pending record exists before the audit line that names it.
            approval_id = approvals.create(
                data_dir, requester=requester, params=received, as_of=as_of_text, task_id=task.task_id
            )
        audit.record(
            data_dir,
            requester=requester,
            as_of=as_of_text,
            request=kind,
            params=received,
            decision=decision,
            reason=reason,
            rows=len(rows),
            suppressed_cells=cells,
            suppressed_weeks=weeks,
            approval_id=approval_id,
        )
        result = {
            "decision": decision,
            "reason": reason,
            "rows": rows,
            "suppressed_cells": cells,
            "suppressed_weeks": weeks,
            "approval_id": approval_id,
        }
        if task is not None:
            task.results.append({"request": kind, "params": _item_params(received), **result})
        return result

    def _allowed(kind: str, params: dict, products: pd.DataFrame) -> tuple[list[dict], int | None, int | None]:
        # decide() has validated the dates, so they parse here.
        start, end = policy.parse_date(params.get("start")), policy.parse_date(params.get("end"))
        if as_of_date and (end is None or end > as_of_date):
            end = as_of_date
        empty = (0, None) if kind != policy.CATEGORY else (None, 0)
        if start and end and start > end:
            return [], *empty
        own = policy.own_products(products, requester)
        if kind == policy.CATEGORY:
            categories = [params["category"]] if params.get("category") else sorted(set(own.category))
            pos = pd.concat([retailer.pos(category=c, start=start, end=end) for c in categories])
        else:
            # compute() narrows to the requested UPCs; fetching all own UPCs avoids re-parsing them.
            pos = retailer.pos(upcs=list(own.upc), start=start, end=end)
        clipped = {**params, "end": end.isoformat() if end else None}
        rows, cells, weeks = policy.compute(requester, kind, clipped, products, pos)
        return _records(rows), cells, weeks

    def list_own_products() -> list[dict]:
        """List the requester's own products at this retailer.

        Returns:
            One dict per product with upc, description, category, sub_category and
            product_size. Use these UPCs and categories in the other tools.
        """
        products = retailer.products()
        own = policy.own_products(products, requester).sort_values("upc")
        return _records(own[PRODUCT_COLUMNS])

    def own_chain_weekly(upcs: list[int] | None = None, start: str | None = None, end: str | None = None) -> dict:
        """Weekly chain-wide sales of the requester's own products.

        Args:
            upcs: Own product UPCs. Omit or leave empty for all own products.
            start: First week_end_date to include, YYYY-MM-DD. Omit for the first week.
            end: Last week_end_date to include, YYYY-MM-DD. Omit for the latest week.

        Returns:
            dict with decision (allow/deny/needs_approval), reason, rows (upc,
            week_end_date, units, spend, avg_price, avg_base_price, feature_share,
            display_share, tpr_share), suppressed_cells, suppressed_weeks and
            approval_id.
        """
        return _request(policy.OWN_CHAIN, {"upcs": upcs, "start": start, "end": end})

    def own_segment_weekly(upcs: list[int] | None = None, start: str | None = None, end: str | None = None) -> dict:
        """Weekly sales of the requester's own products per store segment.

        Args:
            upcs: Own product UPCs. Omit or leave empty for all own products.
            start: First week_end_date to include, YYYY-MM-DD. Omit for the first week.
            end: Last week_end_date to include, YYYY-MM-DD. Omit for the latest week.

        Returns:
            dict with decision, reason, rows (upc, week_end_date, segment and the
            same sales values as own_chain_weekly), suppressed_cells and
            suppressed_weeks. Cells with too few selling stores are suppressed.
        """
        return _request(policy.OWN_SEGMENT, {"upcs": upcs, "start": start, "end": end})

    def own_store_weekly(upcs: list[int] | None = None, start: str | None = None, end: str | None = None) -> dict:
        """Weekly sales of the requester's own products per store. Requires retailer approval.

        Args:
            upcs: Own product UPCs. Omit or leave empty for all own products.
            start: First week_end_date to include, YYYY-MM-DD. Omit for the first week.
            end: Last week_end_date to include, YYYY-MM-DD. Omit for the latest week.

        Returns:
            dict with decision, reason, rows, suppressed_cells, suppressed_weeks and
            approval_id. Store-level data needs the retailer's approval, so rows are
            empty now; approval_id identifies the pending request when one was filed.
        """
        return _request(policy.OWN_STORE, {"upcs": upcs, "start": start, "end": end})

    def category_weekly(category: str | None = None, start: str | None = None, end: str | None = None) -> dict:
        """Weekly chain-wide category totals and the requester's share, for its own categories.

        Args:
            category: One of the requester's own categories. Omit for each own category.
            start: First week_end_date to include, YYYY-MM-DD. Omit for the first week.
            end: Last week_end_date to include, YYYY-MM-DD. Omit for the latest week.

        Returns:
            dict with decision, reason, rows (category, week_end_date, category_units,
            category_spend, own_units_share, own_spend_share), suppressed_cells and
            suppressed_weeks. Weeks dominated by one competitor are suppressed.
        """
        return _request(policy.CATEGORY, {"category": category, "start": start, "end": end})

    return [list_own_products, own_chain_weekly, own_segment_weekly, own_store_weekly, category_weekly]


def release_approved(requester: str, data_dir: Path | str, approval_id: str) -> dict | None:
    """Release the rows of one owner-approved store-level request, at most once.

    Order (spec flow 4):
      1. Load the record. Unknown id or another requester's record -> KeyError. A record
         that is not `approved` -> None (nothing released, nothing written).
      2. Recheck the policy with the record's params. If it is no longer needs_approval,
         approved -> rejected (policy_recheck_failed) and return a deny result.
      3. Read POS through RetailerStore bounded by the record's as-of week and compute
         policy.store_rows. Any error in reading or computing: approved -> abandoned
         (release_failed), then re-raise.
      4. approved -> released. If that transition loses (e.g. a concurrent cancel won),
         return None: no rows and no allow line.
      5. Write the allow/owner_approved audit line. If it fails the exception propagates,
         no rows are returned and the record stays released ("once" means at most once).
      6. Return the result item (request, params, decision allow, reason owner_approved,
         rows, suppressed_cells/weeks None, approval_id).
    A lost race in step 2 (rejected transition not applied) also returns None.
    """
    record = approvals.get(data_dir, approval_id)
    if record is None or record["requester"] != requester:
        raise KeyError(approval_id)
    if record["state"] != "approved":
        return None
    params = record["params"]
    item = {"request": policy.OWN_STORE, "params": _item_params(params), "suppressed_cells": None,
            "suppressed_weeks": None, "approval_id": approval_id}
    retailer = RetailerStore(data_dir, record["as_of"])
    try:
        products = retailer.products()
        verdict = policy.decide(requester, policy.OWN_STORE, params, products)
        if verdict == ("needs_approval", "store_level_requires_approval"):
            own = policy.own_products(products, requester)
            end = policy.parse_date(params.get("end"))
            if retailer.as_of and (end is None or end > retailer.as_of):
                end = retailer.as_of
            start = policy.parse_date(params.get("start"))
            pos = retailer.pos(upcs=list(own.upc), start=start, end=end)
            rows = _records(policy.store_rows(requester, params, products, pos))
    except Exception:
        approvals.transition(data_dir, approval_id, "abandoned", reason="release_failed")
        raise
    if verdict != ("needs_approval", "store_level_requires_approval"):
        changed, _ = approvals.transition(data_dir, approval_id, "rejected", reason="policy_recheck_failed")
        if not changed:
            return None
        return {**item, "decision": "deny", "reason": "policy_recheck_failed", "rows": []}
    changed, _ = approvals.transition(data_dir, approval_id, "released")
    if not changed:
        return None
    audit.record(
        data_dir,
        requester=requester,
        as_of=record["as_of"],
        request=policy.OWN_STORE,
        params=params,
        decision="allow",
        reason="owner_approved",
        rows=len(rows),
        suppressed_cells=None,
        suppressed_weeks=None,
        approval_id=approval_id,
    )
    return {**item, "decision": "allow", "reason": "owner_approved", "rows": rows}
