"""The manufacturer's weekly demand forecast from its own shipments and promotion plan.

A pure function: it reads nothing from disk, and the same inputs give the same output. The
responder tool and the server's receive-side check both call it, so they agree cell by cell.

Shipments of week w replenish the retailer's chain sales of week w - 7 days, so the sales
proxy of sales week s is the `units` of shipment week s + 7 days, and sales week s has the
promotion kind of plan week s (T = PROMO_THRESHOLD):

- strong: feature_share >= T or display_share >= T.
- price: not strong, and the largest of feature/display/tpr share >= T.
- none: no plan row, or the largest share < T. strong or price is a meaningful promotion.

Only sales weeks up to the effective as-of week are used, so shipments after as-of + 7 days
never enter. Per UPC:

- baseline: median proxy of the most recent BASELINE_WEEKS non-promoted sales weeks with a
  proxy in the recent window (the WINDOW_WEEKS sales weeks ending at the as-of week), all of
  them when fewer, or of all window weeks when none is non-promoted. No proxy in the window ->
  no forecast for that UPC.
- lift of kind c (strong, price): median of proxy / baseline over every sales week of kind c up
  to the as-of week that has a proxy; when kind c has none, the same median over the promoted
  weeks of both kinds; 1 when there is no promoted week or the baseline is 0.
- forecast week f (as-of + 7 days x k, k = 1..HORIZON_WEEKS): when plan week f is of kind c,
  lift is c's lift and the forecast is baseline x lift; otherwise lift is 1 and the forecast is
  the baseline. `lift` is the multiplier applied that week.

BASELINE_WEEKS is read at call time, so an evaluation can patch the module attribute.

Rules are specified in docs/business-rules.md.
"""

import datetime as dt
from collections.abc import Iterable

import numpy as np
import pandas as pd

PROMO_THRESHOLD = 0.5
WINDOW_WEEKS = 13
HORIZON_WEEKS = 13
BASELINE_WEEKS = 13

COLUMNS = ["upc", "week_end_date", "forecast_units", "baseline_units", "lift", "promo_planned"]
SHARES = ["feature_share", "display_share", "tpr_share"]

_WEEK = pd.Timedelta(days=7)


def _promo_kinds(promo_plan: pd.DataFrame) -> dict[int, dict[pd.Timestamp, str]]:
    """Promotion kind ("strong" or "price") of each meaningful promotion week, per UPC."""
    strong = (promo_plan.feature_share >= PROMO_THRESHOLD) | (promo_plan.display_share >= PROMO_THRESHOLD)
    promoted = promo_plan[SHARES].max(axis=1) >= PROMO_THRESHOLD
    rows = promo_plan[promoted]
    out: dict[int, dict[pd.Timestamp, str]] = {}
    for upc, week, is_strong in zip(rows.upc, pd.to_datetime(rows.week_end_date), strong[promoted]):
        out.setdefault(int(upc), {})[week] = "strong" if is_strong else "price"
    return out


def _median(values) -> float | None:
    return float(np.median(values)) if len(values) else None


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
    promo = _promo_kinds(promo_plan)
    rows = []
    for upc in sorted({int(u) for u in upcs}):
        kinds = promo.get(upc, {})
        own = sales[sales.upc == upc]
        own = own.assign(kind=[kinds.get(w, "none") for w in own.sales_week])
        window = own[own.sales_week >= window_start]
        if window.empty:
            continue
        plain = window[window.kind == "none"].sort_values(["sales_week", "units"], ascending=False)
        recent = plain.units.iloc[:BASELINE_WEEKS]
        baseline = float(np.median(recent if len(recent) else window.units))
        lifts = {"none": 1.0, "strong": 1.0, "price": 1.0}
        combined = _median(own.units[own.kind != "none"] / baseline) if baseline else None
        if combined is not None:
            for c in ("strong", "price"):
                own_kind = _median(own.units[own.kind == c] / baseline)
                lifts[c] = combined if own_kind is None else own_kind
        for k in range(1, HORIZON_WEEKS + 1):
            week = as_of + k * _WEEK
            lift = lifts[kinds.get(week, "none")]
            rows.append((upc, week, baseline * lift, baseline, lift, week in kinds))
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
