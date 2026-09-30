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
never enter, also in the per-week bases and the post-promotion factor. Per UPC:

- baseline at week a: the window is the WINDOW_WEEKS sales weeks ending at a, using only proxies
  of sales weeks <= a.
  - M: median proxy of the most recent BASELINE_WEEKS non-promoted window weeks with a proxy (all
    of them when fewer), or of all window weeks when none is non-promoted. No proxy in the
    window -> no baseline (no forecast for that UPC at the as-of week).
  - L: the most recent non-promoted window week whose previous week (w - 7 days) is not promoted
    by the plan (no plan row = not promoted). A post-promotion week is never a level week.
  - baseline = LEVEL_WEIGHT x L + (1 - LEVEL_WEIGHT) x M; M when there is no L.
- the current baseline is the baseline at the as-of week.
- base of a past week w, by LIFT_BASE: "current" -> the current baseline; "per_week" -> the
  baseline at w - 7 days. A week whose base is missing or 0 is skipped.
- lift of kind c (strong, price): median of proxy / base over every sales week of kind c up to the
  as-of week that has a proxy; when kind c has none, the same median over the promoted weeks of
  both kinds; 1 when there is none (with "current", also when the current baseline is 0).
- post-promotion week: kind none, and the previous week is strong or price. Post-promotion factor:
  median of proxy / base over the UPC's post-promotion weeks up to the as-of week; when it has none,
  the same median pooled over every UPC in `shipments` (whatever `upcs` is); 1 when none at all.
- forecast week f (as-of + 7 days x k, k = 1..HORIZON_WEEKS): when plan week f is of kind c, lift
  is c's lift; when POST_PROMO is on and f is a post-promotion week (f - 7 days may be the as-of
  week), lift is the post-promotion factor; otherwise 1. The forecast is the current baseline x
  lift. `lift` is the multiplier applied that week; `promo_planned` says whether plan week f is of kind strong or price (post-promotion weeks are False).

BASELINE_WEEKS, LIFT_BASE, POST_PROMO and LEVEL_WEIGHT are read at call time, so an evaluation can
patch the module attributes.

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
LIFT_BASE = "per_week"  # "current" or "per_week"
POST_PROMO = False
LEVEL_WEIGHT = 0.25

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


def _baseline(own: pd.DataFrame, kinds: dict[pd.Timestamp, str], as_of: pd.Timestamp) -> float | None:
    """Baseline of one UPC at `as_of` from its proxies of sales weeks <= `as_of`; None without any."""
    window = own[(own.sales_week >= as_of - (WINDOW_WEEKS - 1) * _WEEK) & (own.sales_week <= as_of)]
    if window.empty:
        return None
    plain = window[window.kind == "none"].sort_values(["sales_week", "units"], ascending=False)
    recent = plain.units.iloc[:BASELINE_WEEKS]
    median = float(np.median(recent if len(recent) else window.units))
    level = plain.units[[w - _WEEK not in kinds for w in plain.sales_week]]
    if level.empty:
        return median
    return LEVEL_WEIGHT * float(level.iloc[0]) + (1 - LEVEL_WEIGHT) * median


def _ratios(own: pd.DataFrame, selected, kinds: dict[pd.Timestamp, str], baseline: float | None) -> list:
    """(kind, proxy / base) of each selected week; the base follows LIFT_BASE, missing or 0 is skipped."""
    rows = own[selected]
    if LIFT_BASE == "per_week":
        bases = [_baseline(own, kinds, w - _WEEK) for w in rows.sales_week]
    else:
        bases = [baseline] * len(rows)
    return [(k, u / b) for k, u, b in zip(rows.kind, rows.units, bases) if b]


def _post_ratios(own: pd.DataFrame, kinds: dict[pd.Timestamp, str], baseline: float | None) -> list[float]:
    """proxy / base of each post-promotion week (kind none, previous week promoted)."""
    post = (own.kind == "none") & np.array([w - _WEEK in kinds for w in own.sales_week], dtype=bool)
    return [r for _, r in _ratios(own, post, kinds, baseline)]


def forecast(
    shipments: pd.DataFrame, promo_plan: pd.DataFrame, upcs: Iterable[int], effective_as_of: dt.date
) -> pd.DataFrame:
    """Forecast rows for the HORIZON_WEEKS weeks after `effective_as_of`, sorted by (upc, week_end_date).

    `shipments` and `promo_plan` are the manufacturer's own rows; only `upcs` are forecast. The
    pooled post-promotion factor reads every UPC in `shipments`, so a UPC's rows do not depend on
    which other UPCs are asked. A UPC without a sales proxy in the recent window has no rows.
    """
    as_of = pd.Timestamp(effective_as_of)
    sales = pd.DataFrame(
        {
            "upc": shipments.upc.astype("int64"),
            "sales_week": pd.to_datetime(shipments.week_end_date) - _WEEK,
            "units": shipments.units.astype(float),
        }
    ).dropna(subset=["units"])
    sales = sales[sales.sales_week <= as_of]
    promo = _promo_kinds(promo_plan)

    def own_rows(upc: int) -> tuple[pd.DataFrame, dict[pd.Timestamp, str]]:
        kinds = promo.get(upc, {})
        own = sales[sales.upc == upc]
        return own.assign(kind=[kinds.get(w, "none") for w in own.sales_week]), kinds

    post: dict[int, list[float]] = {}
    if POST_PROMO:
        for upc in sorted({int(u) for u in sales.upc}):
            own, kinds = own_rows(upc)
            post[upc] = _post_ratios(own, kinds, _baseline(own, kinds, as_of))
    pooled = _median([r for ratios in post.values() for r in ratios])
    rows = []
    for upc in sorted({int(u) for u in upcs}):
        own, kinds = own_rows(upc)
        baseline = _baseline(own, kinds, as_of)
        if baseline is None:
            continue
        lifts = {"none": 1.0, "strong": 1.0, "price": 1.0}
        ratios = _ratios(own, own.kind != "none", kinds, baseline)
        combined = _median([r for _, r in ratios])
        if combined is not None:
            for c in ("strong", "price"):
                own_kind = _median([r for k, r in ratios if k == c])
                lifts[c] = combined if own_kind is None else own_kind
        post_lift = _median(post.get(upc, []))
        if post_lift is None:
            post_lift = 1.0 if pooled is None else pooled
        for k in range(1, HORIZON_WEEKS + 1):
            week = as_of + k * _WEEK
            kind = kinds.get(week, "none")
            lift = lifts[kind]
            if POST_PROMO and kind == "none" and week - _WEEK in kinds:
                lift = post_lift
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
