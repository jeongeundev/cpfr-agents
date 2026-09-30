"""Retailer baseline forecast from own_chain_weekly (①) rows.

Pure function: the input is the ① `policy.compute` result for the requesting
manufacturer (suppressed cells already removed), so every value in the forecast and its
evidence is one that manufacturer can already receive through ①. The retailer does not
know future promotions, so each forecast week equals the recent non-promotion baseline:
the median of the most recent BASELINE_WEEKS non-promotion weeks in the window. An
evaluation command may monkeypatch BASELINE_WEEKS, so `forecast` reads it at call time.
"""

from collections.abc import Sequence
from datetime import date

import pandas as pd

PROMO_THRESHOLD = 0.5
WINDOW_WEEKS = 13
HORIZON_WEEKS = 13
BASELINE_WEEKS = 13

COLUMNS = ["upc", "week_end_date", "retailer_forecast"]
SHARES = ["feature_share", "display_share", "tpr_share"]


def forecast(
    chain_rows: pd.DataFrame, upcs: Sequence[int], effective_as_of: date | pd.Timestamp | str
) -> tuple[pd.DataFrame, list[dict]]:
    """Per-UPC flat baseline forecast for the HORIZON_WEEKS weeks after `effective_as_of`.

    Baseline = median `units` of the most recent BASELINE_WEEKS non-promotion weeks in the
    recent window (effective_as_of - 7 * (WINDOW_WEEKS - 1) days .. effective_as_of, both
    included), or all of them if fewer; if every window week is a promotion week, the
    median of all window weeks. Evidence `weeks` lists exactly the weeks used, ascending.
    A week is a promotion week when its largest share is >= PROMO_THRESHOLD. A UPC with no
    window row has no forecast. Returns (rows sorted by upc, week_end_date; evidence per UPC ascending).
    """
    as_of = pd.Timestamp(effective_as_of)
    start = as_of - pd.Timedelta(days=7 * (WINDOW_WEEKS - 1))
    horizon = [as_of + pd.Timedelta(days=7 * k) for k in range(1, HORIZON_WEEKS + 1)]
    window = chain_rows[
        chain_rows.upc.isin(list(upcs))
        & (chain_rows.week_end_date >= start)
        & (chain_rows.week_end_date <= as_of)
    ]

    out, evidence = [], []
    for upc, rows in sorted(window.groupby("upc"), key=lambda item: item[0]):
        rows = rows.sort_values("week_end_date", kind="stable")
        promo = rows[SHARES].max(axis=1) >= PROMO_THRESHOLD
        used = rows if promo.all() else rows[~promo].tail(BASELINE_WEEKS)
        baseline = float(used.units.median())
        out += [{"upc": int(upc), "week_end_date": w, "retailer_forecast": baseline} for w in horizon]
        evidence.append(
            {
                "upc": int(upc),
                "baseline_units": baseline,
                "weeks": [
                    {"week_end_date": w.strftime("%Y-%m-%d"), "units": int(u)}
                    for w, u in zip(used.week_end_date, used.units)
                ],
            }
        )
    return pd.DataFrame(out, columns=COLUMNS), evidence
