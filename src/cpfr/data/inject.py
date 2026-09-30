"""Plant known effects into real POS so estimation methods can be checked against truth.

`promo_lift` plants one chain-wide promo week for a (upc, week) that had no promotion,
copying each store's flags and discount from a real campaign week of the same upc, so the
planted week looks like the retailer's own promotions. `stockouts` deletes runs of sales.

Truth frames are for the evaluator only; agents must never read them.
"""

import numpy as np
import pandas as pd

KEY = ["store_num", "upc", "week_end_date"]
FLAGS = ["feature", "display", "tpr_only"]
CAMPAIGN_SHARE = 0.5  # share of a week's store rows on feature that makes it a campaign week


def eligible_weeks(pos: pd.DataFrame, upcs: list[int]) -> pd.DataFrame:
    """(upc, week) pairs with no flag in any store row and chain units above zero."""
    rows = pos[pos.upc.isin(upcs)]
    weeks = rows.assign(flagged=rows[FLAGS].ne(0).any(axis=1)).groupby(["upc", "week_end_date"])
    g = weeks.agg(flagged=("flagged", "any"), units=("units", "sum"))
    quiet = g[~g.flagged & (g.units > 0)].reset_index()
    return quiet[["upc", "week_end_date"]].sort_values(["upc", "week_end_date"]).reset_index(drop=True)


def promo_lift(
    pos: pd.DataFrame, upc: int, week: pd.Timestamp, lift: float, seed: int
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Plant one chain-wide promo week at (upc, week), shaped after a random campaign week of that upc.

    Stores flagged in the template sell `lift` times more at the template discount; stores
    without a flag in the template keep their sales and price. Stores missing from the
    template get feature only and the template's mean discount.
    """
    week = pd.Timestamp(week)
    eligible = eligible_weeks(pos, [upc])
    if not (eligible.week_end_date == week).any():
        raise ValueError(f"({upc}, {week.date()}) is not a quiet week with sales")
    rows = pos[pos.upc == upc]
    share = rows.feature.eq(1).groupby(rows.week_end_date).mean()
    campaigns = share.index[share >= CAMPAIGN_SHARE].sort_values()
    if campaigns.empty:
        raise ValueError(f"upc {upc} has no campaign week to copy")
    template_week = campaigns[np.random.default_rng(seed).integers(len(campaigns))]

    tpl = rows[rows.week_end_date == template_week].set_index("store_num")
    disc = 1 - tpl.price / tpl.base_price
    finite = np.isfinite(disc)
    mean_disc = disc[tpl[FLAGS].ne(0).any(axis=1) & finite].mean()
    disc = disc.where(finite, mean_disc)

    mask = ((pos.upc == upc) & (pos.week_end_date == week)).to_numpy()
    target = pos[mask]
    stores = target.store_num
    flags = tpl[FLAGS].reindex(stores).fillna({"feature": 1, "display": 0, "tpr_only": 0})
    rate = disc.reindex(stores).fillna(mean_disc).to_numpy()
    on = flags.ne(0).any(axis=1).to_numpy()

    units = np.where(on, np.round(target.units.to_numpy() * lift), target.units.to_numpy())
    new_price = np.round(target.base_price.to_numpy() * (1 - rate), 2)
    price = np.where(on & ~np.isnan(new_price), new_price, target.price.to_numpy())
    spend = np.where(on, np.round(units * price, 2), target.spend.to_numpy())

    out = pos.copy()
    for c in FLAGS:
        out.loc[mask, c] = flags[c].to_numpy().astype(pos[c].dtype)
    out.loc[mask, "units"] = units.astype(pos.units.dtype)
    out.loc[mask, "price"] = price
    out.loc[mask, "spend"] = spend

    before, after = int(target.units.sum()), int(units.sum())
    truth = pd.DataFrame(
        {
            "upc": [upc],
            "week_end_date": [week],
            "lift": [lift],
            "realized_lift": [after / before],
            "units_before": [before],
            "units_after": [after],
            "template_week": [template_week],
        }
    )
    return out, truth


def stockouts(
    pos: pd.DataFrame, upcs: list[int], n_runs: int, run_weeks: int, seed: int
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Delete consecutive weeks of sales for distinct store-upc pairs, as an out-of-stock would."""
    rng = np.random.default_rng(seed)
    step = pd.Timedelta(weeks=1)
    present = set(pos[KEY].itertuples(index=False, name=None))

    starts = [
        (s, u, w)
        for s, u, w in pos.loc[pos.upc.isin(upcs), KEY].itertuples(index=False, name=None)
        if all((s, u, w + k * step) in present for k in range(run_weeks))
    ]
    runs, used_pairs = [], set()
    for i in rng.permutation(len(starts)):
        s, u, w = starts[i]
        if (s, u) in used_pairs:
            continue
        used_pairs.add((s, u))
        runs += [(s, u, w + k * step, len(used_pairs) - 1) for k in range(run_weeks)]
        if len(used_pairs) == n_runs:
            break

    truth = pd.DataFrame(runs, columns=[*KEY, "run"])
    hit = pos.merge(truth[KEY], on=KEY, how="left", indicator=True)._merge == "both"
    return pos[~hit.to_numpy()].reset_index(drop=True), truth
