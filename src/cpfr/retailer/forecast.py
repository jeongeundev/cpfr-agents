"""Retailer baseline forecast from own_chain_weekly (①) rows.

Pure function: the input is the ① `policy.compute` result for the requesting
manufacturer (suppressed cells already removed), so every value in the forecast and its
evidence is one that manufacturer can already receive through ①. The retailer does not
know future promotions, so each forecast week equals the recent non-promotion baseline:
the median of the most recent BASELINE_WEEKS non-promotion weeks in the window, optionally
blended with the most recent level week (LEVEL_WEIGHT). An evaluation command may
monkeypatch BASELINE_WEEKS and LEVEL_WEIGHT, so `forecast` reads them at call time.
"""

from collections.abc import Sequence
from datetime import date

import pandas as pd

PROMO_THRESHOLD = 0.5
WINDOW_WEEKS = 13
HORIZON_WEEKS = 13
BASELINE_WEEKS = 13
LEVEL_WEIGHT = 0.0

COLUMNS = ["upc", "week_end_date", "retailer_forecast"]
SHARES = ["feature_share", "display_share", "tpr_share"]


def forecast(
    chain_rows: pd.DataFrame, upcs: Sequence[int], effective_as_of: date | pd.Timestamp | str
) -> tuple[pd.DataFrame, list[dict]]:
    """Per-UPC flat baseline forecast for the HORIZON_WEEKS weeks after `effective_as_of`.

    M = median `units` of the most recent BASELINE_WEEKS non-promotion weeks in the recent
    window (effective_as_of - 7 * (WINDOW_WEEKS - 1) days .. effective_as_of, both
    included), or all of them if fewer; if every window week is a promotion week, the
    median of all window weeks. The level week L is the most recent non-promotion window
    week whose previous week (7 days earlier) is not a promotion week; the previous week is
    judged from any `chain_rows` row, even outside the window, and a missing row counts as
    not a promotion. Baseline = LEVEL_WEIGHT * L units + (1 - LEVEL_WEIGHT) * M, or M when
    LEVEL_WEIGHT is 0 or there is no L. Evidence `weeks` lists the weeks used for M, plus
    L when blended, ascending and without duplicates; `baseline_units` is the baseline.
    A week is a promotion week when its largest share is >= PROMO_THRESHOLD. A UPC with no
    window row has no forecast. Returns (rows sorted by upc, week_end_date; evidence per UPC ascending).
    """
    as_of = pd.Timestamp(effective_as_of)
    start = as_of - pd.Timedelta(days=7 * (WINDOW_WEEKS - 1))
    horizon = [as_of + pd.Timedelta(days=7 * k) for k in range(1, HORIZON_WEEKS + 1)]
    requested = chain_rows[chain_rows.upc.isin(list(upcs))]
    window = requested[(requested.week_end_date >= start) & (requested.week_end_date <= as_of)]
    promo_weeks = {
        (upc, w)
        for upc, w, is_promo in zip(
            requested.upc, requested.week_end_date, requested[SHARES].max(axis=1) >= PROMO_THRESHOLD
        )
        if is_promo
    }

    out, evidence = [], []
    for upc, rows in sorted(window.groupby("upc"), key=lambda item: item[0]):
        rows = rows.sort_values("week_end_date", kind="stable")
        promo = rows[SHARES].max(axis=1) >= PROMO_THRESHOLD
        used = rows if promo.all() else rows[~promo].tail(BASELINE_WEEKS)
        baseline = float(used.units.median())
        if LEVEL_WEIGHT > 0 and not promo.all():
            level = rows[~promo][
                [(upc, w - pd.Timedelta(days=7)) not in promo_weeks for w in rows[~promo].week_end_date]
            ].tail(1)
            if not level.empty:
                baseline = LEVEL_WEIGHT * float(level.units.iloc[0]) + (1 - LEVEL_WEIGHT) * baseline
                used = pd.concat([used, level]).drop_duplicates("week_end_date").sort_values("week_end_date")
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
