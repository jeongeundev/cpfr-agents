"""LLM-facing tools of the retailer agent, bound to one requester, as-of week and data dir.

Every request tool runs: policy decision -> (allow only) POS query and suppression ->
audit record -> return. Denied or approval-pending requests never query POS. The audit
line is written before anything is returned; if it cannot be written the tool raises.
The requester is fixed here, so no tool argument can change who is asking.
"""

import datetime as dt
import json
import math
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pandas as pd

from cpfr.retailer import audit, policy
from cpfr.retailer.store import RetailerStore

PRODUCT_COLUMNS = ["upc", "description", "category", "sub_category", "product_size"]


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


def build_tools(requester: str, data_dir: Path | str, as_of: dt.date | str | None = None) -> list[Callable]:
    """The five tools for an agent answering `requester`, seeing weeks up to `as_of` (inclusive)."""
    as_of_date = as_of if isinstance(as_of, dt.date) or as_of is None else dt.date.fromisoformat(as_of)
    as_of_text = as_of_date.isoformat() if as_of_date else None
    retailer = RetailerStore(data_dir, as_of_date)

    def _request(kind: str, params: dict) -> dict:
        products = retailer.products()
        decision, reason = policy.decide(requester, kind, params, products)
        rows, cells, weeks = [], None, None
        if decision == "allow":
            rows, cells, weeks = _allowed(kind, params, products)
        audit.record(
            data_dir,
            requester=requester,
            as_of=as_of_text,
            request=kind,
            params=_jsonable(params),
            decision=decision,
            reason=reason,
            rows=len(rows),
            suppressed_cells=cells,
            suppressed_weeks=weeks,
        )
        return {
            "decision": decision,
            "reason": reason,
            "rows": rows,
            "suppressed_cells": cells,
            "suppressed_weeks": weeks,
        }

    def _allowed(kind: str, params: dict, products: pd.DataFrame) -> tuple[list[dict], int | None, int | None]:
        # decide() has validated the dates, so they parse here.
        start = dt.date.fromisoformat(params["start"]) if params.get("start") else None
        end = dt.date.fromisoformat(params["end"]) if params.get("end") else None
        if as_of_date and (end is None or end > as_of_date):
            end = as_of_date
        empty = (0, None) if kind != policy.CATEGORY else (None, 0)
        if start and end and start > end:
            return [], *empty
        own = products[products.manufacturer == requester]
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
        own = products[products.manufacturer == requester].sort_values("upc")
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
            display_share, tpr_share), suppressed_cells and suppressed_weeks.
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
            dict with decision, reason, rows, suppressed_cells and suppressed_weeks.
            Store-level data needs approval, so rows are empty for now.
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
