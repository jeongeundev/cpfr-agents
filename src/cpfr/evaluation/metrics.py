"""Evaluator-only scoring: origins, chain actuals, promo cells and kinds, WAPE/bias, shipment rounding.

Pure functions over DataFrames. Actuals, naive, promo-cell labels and promo kinds are computed here
only; organization code never sees them.
"""

from collections.abc import Sequence
from datetime import date

import pandas as pd

from cpfr.data.backtest import split
from cpfr.retailer.forecast import PROMO_THRESHOLD, SHARES

STEP_DAYS = 91
MIN_HISTORY_DAYS = 84
FORECASTS = ["retailer", "manufacturer", "consensus", "naive"]
SOURCES = ["average", "manufacturer", "retailer"]
KEY = ["upc", "week_end_date"]
PROMO_KINDS = ["both", "display", "feature", "price", "none"]
DEV_END = date(2010, 12, 31)  # origins on or before this date form the dev (tuning) period


def origins(pos: pd.DataFrame) -> list[date]:
    """Origins stepping back 13 weeks from the week before the holdout, ascending.

    An origin t is kept only when t >= first raw week + 84 days (13+ sales weeks up to t).
    """
    try:
        holdout = split(pos)[1]
    except IndexError:
        return []
    first = pd.Timestamp(pos.week_end_date.min())
    t = pd.Timestamp(holdout.week_end_date.min()) - pd.Timedelta(days=7)
    out = []
    while t >= first + pd.Timedelta(days=MIN_HISTORY_DAYS):
        out.append(t.date())
        t -= pd.Timedelta(days=STEP_DAYS)
    return sorted(out)


def actuals(pos: pd.DataFrame, upcs: Sequence[int]) -> pd.DataFrame:
    """Chain total `units` per (upc, week) for `upcs`, summed as-is. Absent pairs have no row."""
    rows = pos[pos.upc.isin(list(upcs))]
    out = rows.groupby(KEY, as_index=False).units.sum().rename(columns={"units": "actual"})
    return out.sort_values(KEY, kind="stable").reset_index(drop=True)[[*KEY, "actual"]]


def actual_at(actual: pd.DataFrame, keys: pd.DataFrame) -> pd.Series:
    """Actual per (upc, week_end_date) row of `keys`, 0 where `actual` has no row."""
    left = keys[KEY].assign(week_end_date=pd.to_datetime(keys.week_end_date)).reset_index(drop=True)
    right = actual.assign(week_end_date=pd.to_datetime(actual.week_end_date))
    merged = left.merge(right, on=KEY, how="left")
    return merged.actual.fillna(0).astype(int)


def is_promo(promo_plan: pd.DataFrame, cells: pd.DataFrame) -> pd.Series:
    """True per cell when a plan row exists and its largest share is >= PROMO_THRESHOLD."""
    plan = promo_plan[promo_plan[SHARES].max(axis=1) >= PROMO_THRESHOLD]
    promoted = set(zip(plan.upc.astype(int), pd.to_datetime(plan.week_end_date)))
    keys = zip(cells.upc.astype(int), pd.to_datetime(cells.week_end_date))
    return pd.Series([k in promoted for k in keys], dtype=bool)


def promo_kind(promo_plan: pd.DataFrame, cells: pd.DataFrame) -> pd.Series:
    """Promo kind per cell, T = PROMO_THRESHOLD.

    "none" when no plan row exists or its largest share is < T; otherwise "both" (feature and
    display >= T), "display" (display only), "feature" (feature only), else "price".
    Computed here, not imported from organization code; `!= "none"` always equals `is_promo`.
    """
    t = PROMO_THRESHOLD
    plan = promo_plan[promo_plan[SHARES].max(axis=1) >= t]
    feature = plan.feature_share >= t
    display = plan.display_share >= t
    kinds = [
        "both" if f and d else "display" if d else "feature" if f else "price"
        for f, d in zip(feature, display)
    ]
    kind_of = dict(zip(zip(plan.upc.astype(int), pd.to_datetime(plan.week_end_date)), kinds))
    keys = zip(cells.upc.astype(int), pd.to_datetime(cells.week_end_date))
    return pd.Series([kind_of.get(k, "none") for k in keys], dtype=object)


def _ratio(num: float, den: float) -> float | None:
    return None if den == 0 else float(num / den)


def _group(cells: pd.DataFrame) -> dict:
    a = cells.actual.astype(float)
    total = float(a.sum())
    out = {"cells": int(len(cells))}
    for f in FORECASTS:
        err = cells[f].astype(float) - a
        out[f] = {"wape": _ratio(float(err.abs().sum()), total), "bias": _ratio(float(err.sum()), total)}
    return out


def score(cells: pd.DataFrame) -> dict:
    """Pooled WAPE/bias of the four forecasts, overall and by promo, source, origin, period and promo kind.

    `cells` has the cells.csv columns with `promo` as bool, `promo_kind` as a PROMO_KINDS string and
    `as_of` as a YYYY-MM-DD string. Period "dev" is as_of <= DEV_END, "test" the rest.
    `by_promo_kind` is {kind: {overall, dev, test}} with every key present even when empty.
    """
    promo = cells.promo.astype(bool)
    kind = cells["promo_kind"].astype(str)
    dev = cells.as_of.astype(str) <= DEV_END.isoformat()
    return {
        "overall": _group(cells),
        "by_promo": {"promo": _group(cells[promo]), "non_promo": _group(cells[~promo])},
        "by_source": {s: _group(cells[cells.source == s]) for s in SOURCES},
        "by_origin": {str(k): _group(g) for k, g in cells.groupby("as_of", sort=True)},
        "by_period": {"dev": _group(cells[dev]), "test": _group(cells[~dev])},
        "by_promo_kind": {
            k: {
                "overall": _group(cells[kind == k]),
                "dev": _group(cells[(kind == k) & dev]),
                "test": _group(cells[(kind == k) & ~dev]),
            }
            for k in PROMO_KINDS
        },
    }


def shipment_rounding(shipments: pd.DataFrame, actual: pd.DataFrame) -> dict:
    """Upward bias of shipments (case-rounded sales) against chain actuals.

    Pairs each shipment row at week w for a UPC in `actual` with sales week w - 7 days
    (actual 0 when that sales week has no row); diff = shipment units - actual.
    """
    ship = shipments[shipments.upc.isin(actual.upc.unique())]
    sales_keys = pd.DataFrame(
        {"upc": ship.upc.values, "week_end_date": pd.to_datetime(ship.week_end_date).values - pd.Timedelta(days=7)}
    )
    sold = actual_at(actual, sales_keys)
    diff = ship.units.reset_index(drop=True).astype(int) - sold
    pairs = int(len(diff))
    return {
        "mean_units_per_week": None if pairs == 0 else float(diff.mean()),
        "relative": None if pairs == 0 else _ratio(float(diff.sum()), float(sold.sum())),
        "pairs": pairs,
    }
