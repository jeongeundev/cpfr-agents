"""The manufacturer's weekly demand forecast from its own shipments and promotion plan.

A pure function: it reads nothing from disk, and the same inputs give the same output. The
responder tool and the server's receive-side check both call it, so they agree cell by cell.

Shipments of week w replenish the retailer's chain sales of week w - 7 days, so the sales
proxy of sales week s is the `units` of shipment week s + 7 days, and sales week s counts as
promoted when plan week s is a meaningful promotion (largest of feature/display/tpr share
>= PROMO_THRESHOLD; a week without a plan row is not a promotion). Only sales weeks up to the
effective as-of week are used, so shipments after as-of + 7 days never enter. Per UPC:

- baseline: median proxy of the non-promoted sales weeks in the recent window (the
  WINDOW_WEEKS sales weeks ending at the as-of week), or of all window weeks when none is
  non-promoted. No proxy in the window -> no forecast for that UPC.
- lift: median of proxy / baseline over every promoted sales week up to the as-of week that has
  a proxy; 1 when there is none or the baseline is 0.
- forecast week f (as-of + 7 days x k, k = 1..HORIZON_WEEKS): baseline x lift when plan week f
  is a meaningful promotion, else baseline.

Rules are specified in docs/business-rules.md.
"""

import datetime as dt
from collections.abc import Iterable

import numpy as np
import pandas as pd

PROMO_THRESHOLD = 0.5
WINDOW_WEEKS = 13
HORIZON_WEEKS = 13

COLUMNS = ["upc", "week_end_date", "forecast_units", "baseline_units", "lift", "promo_planned"]
SHARES = ["feature_share", "display_share", "tpr_share"]

_WEEK = pd.Timedelta(days=7)


def _promo_weeks(promo_plan: pd.DataFrame) -> dict[int, set[pd.Timestamp]]:
    """Meaningful promotion weeks per UPC."""
    promoted = promo_plan[promo_plan[SHARES].max(axis=1) >= PROMO_THRESHOLD]
    out: dict[int, set[pd.Timestamp]] = {}
    for upc, week in zip(promoted.upc, pd.to_datetime(promoted.week_end_date)):
        out.setdefault(int(upc), set()).add(week)
    return out


def forecast(
    shipments: pd.DataFrame, promo_plan: pd.DataFrame, upcs: Iterable[int], effective_as_of: dt.date
) -> pd.DataFrame:
    """Forecast rows for the HORIZON_WEEKS weeks after `effective_as_of`, sorted by (upc, week_end_date).

    `shipments` and `promo_plan` are the manufacturer's own rows; only `upcs` are forecast.
    A UPC without a sales proxy in the recent window has no rows.
    """
    as_of = pd.Timestamp(effective_as_of)
    window_start = as_of - (WINDOW_WEEKS - 1) * _WEEK
    sales = pd.DataFrame(
        {
            "upc": shipments.upc.astype("int64"),
            "sales_week": pd.to_datetime(shipments.week_end_date) - _WEEK,
            "units": shipments.units.astype(float),
        }
    ).dropna(subset=["units"])
    sales = sales[sales.sales_week <= as_of]
    promo = _promo_weeks(promo_plan)
    rows = []
    for upc in sorted({int(u) for u in upcs}):
        own = sales[sales.upc == upc]
        promoted = promo.get(upc, set())
        is_promo = own.sales_week.isin(promoted)
        window = own[own.sales_week >= window_start]
        if window.empty:
            continue
        plain = window.units[~window.sales_week.isin(promoted)]
        baseline = float(np.median(plain if len(plain) else window.units))
        ratios = own.units[is_promo] / baseline if baseline else []
        lift = float(np.median(ratios)) if len(ratios) else 1.0
        for k in range(1, HORIZON_WEEKS + 1):
            week = as_of + k * _WEEK
            planned = week in promoted
            rows.append((upc, week, baseline * lift if planned else baseline, baseline, lift, planned))
    out = pd.DataFrame(rows, columns=COLUMNS)
    return out.astype(
        {
            "upc": "int64",
            "week_end_date": "datetime64[ns]",
            "forecast_units": float,
            "baseline_units": float,
            "lift": float,
            "promo_planned": bool,
        }
    )
