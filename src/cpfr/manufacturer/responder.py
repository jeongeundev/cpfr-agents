"""The manufacturer's responder: an LLM agent that answers a retailer through policy-gated tools only.

This is separate from the staff agent in `cpfr.manufacturer.agent`, which serves the
manufacturer's own planners and sees raw plan and shipment rows. The responder has three
tools and none of them returns raw rows or talks to the retailer:
`list_own_products` (not audited), `promo_plan_weekly` and `shipments_weekly`.

Every request tool runs: policy decision -> (allow only) plan/shipment query and row
selection -> audit record -> return. A denied request never queries plan or shipment rows.
The audit line is written before anything is returned; if it cannot be written the tool
raises. The requester (the retailer named by the caller's token), as-of week and data dir
are bound when the tools are built, so no tool argument can change them.

The effective as-of week is the configured one, or the last shipment week when none is set;
the plan horizon ends 91 days after it. Audit lines report the configured as-of (null if unset).

Per-task result collection: the server enters `task_results()` around each A2A task's run.
Inside it, each request tool appends {request, params: {upcs, start, end}, decision, reason,
rows} to the yielded list after its audit line is written. The list lives in a ContextVar;
ADK runs sync tools under `contextvars.copy_context()` (inline or in a worker thread), so the
tool appends to the same list object the server holds. Without it, nothing is collected.
"""

import contextlib
import contextvars
import datetime as dt
import math
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np
import pandas as pd
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm

from cpfr.manufacturer import audit, policy
from cpfr.manufacturer.agent import DEFAULT_MODEL
from cpfr.manufacturer.store import ManufacturerStore

PRODUCT_COLUMNS = ["upc", "description", "category", "sub_category", "product_size"]

INSTRUCTION = """\
You are the data agent of a consumer goods manufacturer, answering requests from a grocery retailer
in a CPFR (collaborative forecasting) setting.

- Answer only with numbers returned by your tools. Never guess or invent values.
- Your tools: list_own_products lists your own products and UPCs. promo_plan_weekly returns the
  weekly promotion plan. shipments_weekly returns weekly shipments to the retailer.
- Requests arrive in a fixed form: answer this promo_plan_weekly or shipments_weekly request using
  the tool of the same name with upcs, start and end. Call that tool with those arguments.
  Upcs all means all of your own products, so omit upcs. Start any or end any means no date
  limit, so omit that date. Dates are YYYY-MM-DD week-ending dates.
- Every tool result has a decision and a reason. Report both. If the decision is deny, tell the
  retailer the request was refused and give the reason; no data was released.
- The promotion plan is shared at most 13 weeks ahead; requests beyond that are refused by policy.
- There are no tools for any other data, such as other manufacturers' products, costs, or
  forecasts. Decline such requests.
"""

_RESULTS: contextvars.ContextVar[list[dict] | None] = contextvars.ContextVar("cpfr_responder_results", default=None)


@contextlib.contextmanager
def task_results() -> Iterator[list[dict]]:
    """Collect this context's request-tool results into the yielded list (one A2A task)."""
    results: list[dict] = []
    token = _RESULTS.set(results)
    try:
        yield results
    finally:
        _RESULTS.reset(token)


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


def build_responder_tools(requester: str, data_dir: Path | str, as_of: dt.date | str | None = None) -> list[Callable]:
    """The three responder tools answering `requester`; shipments visible up to `as_of` + 7 days."""
    store = ManufacturerStore(data_dir, as_of)
    as_of_text = store.as_of.isoformat() if store.as_of else None

    def _request(kind: str, params: dict) -> dict:
        effective = store.as_of or store.last_week
        own_upcs = [int(u) for u in store.products().upc]
        decision, reason = policy.decide(kind, params, own_upcs, policy.horizon_end(effective))
        rows = []
        if decision == "allow":
            read = store.promo_plan if kind == policy.PROMO_PLAN else store.shipments
            # Own UPCs only: compute() cannot recheck ownership. decide() validated the dates.
            frame = read(upcs=own_upcs, start=params["start"], end=params["end"])
            rows = _records(policy.compute(kind, params, frame, effective))
        audit.record(
            data_dir,
            requester=requester,
            as_of=as_of_text,
            request=kind,
            params=params,
            decision=decision,
            reason=reason,
            rows=len(rows),
        )
        result = {"decision": decision, "reason": reason, "rows": rows}
        collected = _RESULTS.get()
        if collected is not None:
            collected.append({"request": kind, "params": dict(params), **result})
        return result

    def list_own_products() -> list[dict]:
        """List your own products.

        Returns:
            One dict per product with upc, description, category, sub_category and
            product_size.
        """
        own = store.products().sort_values("upc")
        return _records(own[PRODUCT_COLUMNS])

    def promo_plan_weekly(upcs: list[int] | None = None, start: str | None = None, end: str | None = None) -> dict:
        """Weekly promotion plan of your own products, up to 13 weeks ahead.

        Args:
            upcs: Own product UPCs. Omit or leave empty for all own products.
            start: First week_end_date to include, YYYY-MM-DD. Omit for no lower limit.
            end: Last week_end_date to include, YYYY-MM-DD. Omit for the end of the plan window.

        Returns:
            dict with decision (allow/deny), reason and rows (upc, week_end_date,
            feature_share, display_share, tpr_share, avg_discount).
        """
        return _request(policy.PROMO_PLAN, {"upcs": upcs, "start": start, "end": end})

    def shipments_weekly(upcs: list[int] | None = None, start: str | None = None, end: str | None = None) -> dict:
        """Weekly shipments of your own products to the retailer.

        Args:
            upcs: Own product UPCs. Omit or leave empty for all own products.
            start: First week_end_date to include, YYYY-MM-DD. Omit for the first week.
            end: Last week_end_date to include, YYYY-MM-DD. Omit for the latest week.

        Returns:
            dict with decision (allow/deny), reason and rows (upc, week_end_date,
            cases, units).
        """
        return _request(policy.SHIPMENTS, {"upcs": upcs, "start": start, "end": end})

    return [list_own_products, promo_plan_weekly, shipments_weekly]


def build_responder_agent(
    requester: str,
    data_dir: Path | str,
    as_of: dt.date | str | None = None,
    model: str | BaseLlm = DEFAULT_MODEL,
) -> LlmAgent:
    """A responder agent answering `requester` from `data_dir`/manufacturer; does not call the model."""
    return LlmAgent(
        name="manufacturer_responder",
        model=model,
        description="Manufacturer data agent that releases only export-policy-approved results to a retailer.",
        instruction=INSTRUCTION,
        tools=build_responder_tools(requester, data_dir, as_of),
    )
