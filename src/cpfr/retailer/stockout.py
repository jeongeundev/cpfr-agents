"""Retailer stockout estimate from store-level POS.

Pure function over `RetailerStore.pos` rows; it reads no files. Only the retailer has
store-level sales, so this lives on the retailer side. It belongs to the retailer staff
side (planner, forecast): the responder server also answers competing manufacturers, so
responder modules must not import it (the boundary test enforces this). It is not an LLM
tool and is not wired into export, forecast or the agreed-forecast round.

A candidate cell (store s, upc u, week w) is one of the first MAX_GAP_WEEKS empty weeks
after the pair's last row before w. Each cell is flagged using rows up to w only (no
look-ahead: whether the pair sells again later is not used), so a later forecast use can
apply the same rule. Its estimate is the store baseline times the same-week chain ratio.
"""

from collections.abc import Sequence
from datetime import date

import numpy as np
import pandas as pd

MAX_GAP_WEEKS = 4
WINDOW_START_DAYS = 91
WINDOW_END_DAYS = 7

KEY = ["store_num", "upc", "week_end_date"]
COLUMNS = ["store_num", "upc", "week_end_date", "weeks_missing", "baseline", "chain_ratio", "estimate"]
PROMO_FLAGS = ["feature", "display", "tpr_only"]


def _empty() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "store_num": pd.Series(dtype="int64"),
            "upc": pd.Series(dtype="int64"),
            "week_end_date": pd.Series(dtype="datetime64[ns]"),
            "weeks_missing": pd.Series(dtype="int64"),
            "baseline": pd.Series(dtype="float64"),
            "chain_ratio": pd.Series(dtype="float64"),
            "estimate": pd.Series(dtype="float64"),
        },
        columns=COLUMNS,
    )


def _baseline(pair: tuple[np.ndarray, np.ndarray, np.ndarray], w: pd.Timestamp) -> float | None:
    """Store baseline at week w: median units of the pair's non-promotion rows with week in
    [w - 91 days, w - 7 days]; all window rows if none is non-promotion; None if no window row."""
    weeks, units, plain = pair
    lo = np.searchsorted(weeks, np.datetime64(w - pd.Timedelta(days=WINDOW_START_DAYS)), "left")
    hi = np.searchsorted(weeks, np.datetime64(w - pd.Timedelta(days=WINDOW_END_DAYS)), "right")
    if lo >= hi:
        return None
    window_units, window_plain = units[lo:hi], plain[lo:hi]
    used = window_units[window_plain] if window_plain.any() else window_units
    return float(np.median(used))


def estimate(pos: pd.DataFrame, upcs: Sequence[int], as_of: date | pd.Timestamp | str) -> pd.DataFrame:
    """Stockout candidate cells up to `as_of` for every (store, upc) pair of `upcs`.

    Uses rows with week_end_date <= as_of, keeping the first row per (store_num, upc,
    week_end_date) (two store numbers appear under two segments in the retailer DB).
    A candidate week w is last_row_week + 7k days for k = 1..MAX_GAP_WEEKS, before the pair's
    next row and <= as_of; weeks_missing = k. baseline = store baseline (see `_baseline`);
    chain_ratio = sum(units) / sum(baseline) over stores with a row for (upc, w) and a
    non-null baseline, or 1.0 if there is none or the baseline sum is 0; estimate =
    baseline * chain_ratio (null when baseline is null). Returns COLUMNS sorted by
    (upc, week_end_date, store_num); empty frame with COLUMNS if there is no candidate.
    """
    cutoff = pd.Timestamp(as_of)
    rows = pos.loc[pos.upc.isin([int(u) for u in upcs]), [*KEY, "units", *PROMO_FLAGS]].copy()
    rows["week_end_date"] = pd.to_datetime(rows.week_end_date)
    rows = rows[rows.week_end_date <= cutoff].drop_duplicates(KEY, keep="first")
    if rows.empty:
        return _empty()
    rows = rows.sort_values(KEY, kind="stable")
    rows["plain"] = (rows[PROMO_FLAGS] == 0).all(axis=1)

    pairs = {
        (int(s), int(u)): (
            g.week_end_date.to_numpy(dtype="datetime64[ns]"),
            g.units.to_numpy(dtype="float64"),
            g.plain.to_numpy(dtype=bool),
        )
        for (s, u), g in rows.groupby(["store_num", "upc"], sort=True)
    }

    candidates = []
    for (store, upc), (weeks, _, _) in pairs.items():
        stamps = [pd.Timestamp(w) for w in weeks] + [None]
        for last, nxt in zip(stamps[:-1], stamps[1:]):
            for k in range(1, MAX_GAP_WEEKS + 1):
                w = last + pd.Timedelta(days=7 * k)
                if w > cutoff or (nxt is not None and w >= nxt):
                    break
                candidates.append((store, upc, w, k))
    if not candidates:
        return _empty()

    sellers = rows.groupby(["upc", "week_end_date"])
    ratios: dict[tuple[int, pd.Timestamp], float] = {}
    out = []
    for store, upc, w, k in candidates:
        if (upc, w) not in ratios:
            sold = baseline_sum = 0.0
            if (upc, w) in sellers.groups:
                for other in sellers.get_group((upc, w)).itertuples():
                    b = _baseline(pairs[(int(other.store_num), upc)], w)
                    if b is not None:
                        sold += float(other.units)
                        baseline_sum += b
            ratios[(upc, w)] = sold / baseline_sum if baseline_sum != 0 else 1.0
        ratio = ratios[(upc, w)]
        base = _baseline(pairs[(store, upc)], w)
        out.append(
            {
                "store_num": store,
                "upc": upc,
                "week_end_date": w,
                "weeks_missing": k,
                "baseline": np.nan if base is None else base,
                "chain_ratio": ratio,
                "estimate": np.nan if base is None else base * ratio,
            }
        )
    result = pd.DataFrame(out, columns=COLUMNS).astype(
        {"store_num": "int64", "upc": "int64", "weeks_missing": "int64", "baseline": "float64",
         "chain_ratio": "float64", "estimate": "float64"}
    )
    result["week_end_date"] = pd.to_datetime(result.week_end_date)
    return result.sort_values(["upc", "week_end_date", "store_num"], kind="stable").reset_index(drop=True)
