"""Deterministic export policy for requests from a retailer to the manufacturer.

`decide` judges a request from the own-product UPC set and the plan horizon end alone, so a
denied request never touches plan or shipment rows. `compute` runs only for allowed requests
and selects rows; plan and shipment values are exported as stored, forecast values as computed by
`cpfr.manufacturer.forecast`. The effective as-of week used by the rules
is the configured as-of week, or the last shipment week when none is set. Rules are specified
in docs/business-rules.md.
"""

import datetime as dt
import re
from collections.abc import Collection

import pandas as pd

HORIZON_DAYS = 91
SHIPMENT_LAG_DAYS = 7

PROMO_PLAN = "promo_plan_weekly"
SHIPMENTS = "shipments_weekly"
FORECAST = "forecast_weekly"
REQUESTS = {PROMO_PLAN, SHIPMENTS, FORECAST}
HORIZON_REQUESTS = {PROMO_PLAN, FORECAST}

DECISIONS = {"allow", "deny"}
REASONS = {"ok", "invalid_request", "not_own_product", "beyond_horizon"}

KEYS = ["upc", "week_end_date"]
PROMO_COLUMNS = ["feature_share", "display_share", "tpr_share", "avg_discount"]
SHIPMENT_COLUMNS = ["cases", "units"]
FORECAST_COLUMNS = ["forecast_units", "baseline_units", "lift", "promo_planned"]

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def horizon_end(effective_as_of: dt.date) -> dt.date:
    """Last day of the promotion plan window a retailer may see."""
    return effective_as_of + dt.timedelta(days=HORIZON_DAYS)


def parse_date(value) -> dt.date | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise ValueError(value)
    return dt.date.fromisoformat(value)


def parse_upc(value) -> int:
    if isinstance(value, bool):
        raise ValueError(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        return int(value.strip())
    raise ValueError(value)


def _parse_args(request: str, params: dict) -> dict:
    """Normalize request args; raises ValueError on an unknown request or any malformed value."""
    if request not in REQUESTS:
        raise ValueError(f"unknown request: {request}")
    start, end = parse_date(params.get("start")), parse_date(params.get("end"))
    if start and end and start > end:
        raise ValueError("start > end")
    upcs = params.get("upcs")
    if upcs is not None and not isinstance(upcs, (list, tuple)):
        raise ValueError(upcs)
    return {"upcs": [parse_upc(u) for u in upcs or []], "start": start, "end": end}


def decide(request: str, params: dict, own_upcs: Collection[int], horizon_end: dt.date) -> tuple[str, str]:
    """Judge a request without reading plan or shipment rows. The first matching rule wins."""
    try:
        parsed = _parse_args(request, params)
    except ValueError:
        return "deny", "invalid_request"
    if not set(parsed["upcs"]) <= set(own_upcs):
        return "deny", "not_own_product"
    if request in HORIZON_REQUESTS and any(d and d > horizon_end for d in (parsed["start"], parsed["end"])):
        return "deny", "beyond_horizon"
    return "allow", "ok"


def compute(request: str, params: dict, frame: pd.DataFrame, effective_as_of: dt.date) -> pd.DataFrame:
    """Rows to export for an allowed request, sorted by (upc, week_end_date).

    `frame` is the manufacturer's own promo_plan or shipments rows, or its forecast frame (own
    UPCs only). Empty or omitted `upcs` means every own product. The promotion plan and the
    forecast stop at the horizon end, and the forecast has no rows at or before effective_as_of;
    shipments stop at effective_as_of + SHIPMENT_LAG_DAYS, silently clipping longer periods.
    Ownership cannot be rechecked here, so the caller must have run `decide` first.
    """
    parsed = _parse_args(request, params)  # raises for invalid requests
    if request in HORIZON_REQUESTS:
        limit = horizon_end(effective_as_of)
        columns = PROMO_COLUMNS if request == PROMO_PLAN else FORECAST_COLUMNS
        if any(d and d > limit for d in (parsed["start"], parsed["end"])):
            raise ValueError("compute is only for allowed requests")
    else:
        limit, columns = effective_as_of + dt.timedelta(days=SHIPMENT_LAG_DAYS), SHIPMENT_COLUMNS
    end = min(parsed["end"], limit) if parsed["end"] else limit
    weeks = pd.to_datetime(frame.week_end_date)
    keep = weeks <= pd.Timestamp(end)
    if parsed["start"]:
        keep &= weeks >= pd.Timestamp(parsed["start"])
    if request == FORECAST:
        keep &= weeks > pd.Timestamp(effective_as_of)
    if parsed["upcs"]:
        keep &= frame.upc.isin(parsed["upcs"])
    out = frame.loc[keep, KEYS + columns]
    return out.sort_values(KEYS, kind="stable").reset_index(drop=True)
