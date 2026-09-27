"""Plant known effects into real POS so estimation methods can be checked against truth.

Truth frames are for the evaluator only; agents must never read them.
"""

import numpy as np
import pandas as pd

KEY = ["store_num", "upc", "week_end_date"]


def promo_lift(
    pos: pd.DataFrame, upcs: list[int], n_rows: int, lift: float, seed: int
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Turn random non-promo rows into featured weeks that sell `lift` times more."""
    rng = np.random.default_rng(seed)
    quiet = pos[pos.upc.isin(upcs) & (pos.feature == 0) & (pos.display == 0) & (pos.tpr_only == 0)]
    idx = rng.choice(quiet.index.to_numpy(), size=n_rows, replace=False)

    out = pos.copy()
    out.loc[idx, "units"] = (out.loc[idx, "units"] * lift).round().astype(out.units.dtype)
    out.loc[idx, "spend"] = (out.loc[idx, "units"] * out.loc[idx, "price"]).round(2)
    out.loc[idx, "feature"] = 1

    truth = pos.loc[idx, KEY].sort_values(KEY).reset_index(drop=True)
    truth["lift"] = lift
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
