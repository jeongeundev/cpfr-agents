"""Lift-correction tuning command: score each manufacturer lift candidate on the dev-period origins only.

`python -m cpfr.evaluation.tune [data_dir]` runs every origin with as_of <= DEV_END once per
candidate in CANDIDATES: `current` (the 0016 lift), then `price_kinds` (price weeks take the kinds
lift), `smear` (retransformation correction) and `recency` (52-week half-life fit weights), each
changing one switch from `current`. During each run only, the manufacturer module's LIFT_PRICE,
LIFT_SMEAR and LIFT_HALF_LIFE_WEEKS are swapped in, then restored even on an exception. Every other
forecast constant of both organizations (LIFT_MODEL and LIFT_INTERCEPT included) is left alone; the
values in use are reported as `fixed`. Test-period origins are never run. Inside the same swap, each
candidate counts its scored promotion cells by lift source (`regression_cells`: the fit's lift,
`fallback_cells`: the kinds lift, `price_cells`: the kinds lift for a price week under LIFT_PRICE
"kinds") with the manufacturer's `lift_sources` on the whole shipment and plan files at each origin.

The choice compares the dev WAPE of the manufacturer forecast on promotion cells
(`by_promo.promo.manufacturer.wape`). It keeps `current` unless another candidate is at least
MIN_GAIN (1 percentage point) below it; among those the lowest wins, ties going to the earlier
candidate, and a null WAPE is never chosen. A null `current` WAPE makes the choice null. The overall
WAPE and the retailer and consensus errors are reported only. The summary is written to
<data_dir>/evaluation/tune/summary.json (also printed). The command does not change organization
code; a person copies `chosen` into the module. Exit 0 (current kept included), 1 when the choice
is null, 2 when an input file is missing.
"""

import datetime as dt
import json
import sys
from pathlib import Path

import pandas as pd

import cpfr.manufacturer.forecast as m_forecast
import cpfr.retailer.forecast as r_forecast
from cpfr.evaluation.backtest import _cells, _lift_counts, _load, _missing
from cpfr.evaluation.metrics import DEV_END, origins, score
from cpfr.evaluation.runner import MANUFACTURER, run_origin

_CURRENT = {"LIFT_PRICE": "regression", "LIFT_SMEAR": False, "LIFT_HALF_LIFE_WEEKS": None}
CANDIDATES = (
    ("current", _CURRENT),
    ("price_kinds", {**_CURRENT, "LIFT_PRICE": "kinds"}),
    ("smear", {**_CURRENT, "LIFT_SMEAR": True}),
    ("recency", {**_CURRENT, "LIFT_HALF_LIFE_WEEKS": 52}),
)
MIN_GAIN = 0.01


def _wape(candidate: dict) -> float | None:
    return candidate["by_promo"]["promo"]["manufacturer"]["wape"]


def choose(candidates: list[dict]) -> dict:
    """A candidate at least MIN_GAIN below current (the first) on promotion cells, lowest first; else current.

    Ties -> the earlier candidate. Null is never chosen; a null current WAPE gives null.
    """
    if not candidates or _wape(candidates[0]) is None:
        return {"manufacturer": None}
    limit = _wape(candidates[0]) - MIN_GAIN + 1e-12  # exactly MIN_GAIN below still qualifies
    better = [c for c in candidates[1:] if _wape(c) is not None and _wape(c) <= limit]
    best = min(better, key=_wape, default=candidates[0])  # min keeps the first tie
    keys = ("name", "lift_price", "lift_smear", "lift_half_life_weeks")
    return {"manufacturer": {k: best[k] for k in keys}}


def _candidate(data_dir: Path, dev: list, name: str, swap: dict, data: tuple) -> dict:
    """One candidate's entry: run_origin at every dev origin and count lift sources, constants swapped."""
    pos, kellogg, plan, shipments = data
    saved = {k: getattr(m_forecast, k) for k in swap}
    try:
        for k, v in swap.items():
            setattr(m_forecast, k, v)
        results = [run_origin(data_dir, t) for t in dev]
        cells = _cells(results, pos, kellogg, plan)
        counts = _lift_counts(cells, shipments, plan, kellogg)
    finally:
        for k, v in saved.items():
            setattr(m_forecast, k, v)
    scored = sum(r["status"] == "completed" for r in results)
    scores = score(cells)
    return {
        "name": name,
        "lift_price": swap["LIFT_PRICE"],
        "lift_smear": swap["LIFT_SMEAR"],
        "lift_half_life_weeks": swap["LIFT_HALF_LIFE_WEEKS"],
        "scored_origins": scored,
        "aborted_origins": len(results) - scored,
        "cells": len(cells),
        "regression_cells": counts["regression"],
        "fallback_cells": counts["kinds"],
        "price_cells": counts["price"],
        "overall": scores["overall"],
        "by_promo": scores["by_promo"],
        "by_source": scores["by_source"],
        "by_promo_kind": scores["by_promo_kind"],
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    data_dir = Path(args[0]) if args else Path("data")
    if _missing(data_dir):
        return 2

    pos, kellogg, plan = _load(data_dir)
    shipments = pd.read_parquet(data_dir / "manufacturer" / "shipments.parquet")
    dev = [t for t in origins(pos) if t <= DEV_END]
    fixed = {
        "lift_kinds": m_forecast.LIFT_KINDS,
        "lift_base": m_forecast.LIFT_BASE,
        "post_promo": m_forecast.POST_PROMO,
        "level_weight": m_forecast.LEVEL_WEIGHT,
        "retailer_level_weight": r_forecast.LEVEL_WEIGHT,
        "lift_min_weeks_per_coef": m_forecast.LIFT_MIN_WEEKS_PER_COEF,
        "lift_model": m_forecast.LIFT_MODEL,
        "lift_intercept": m_forecast.LIFT_INTERCEPT,
        "lift_share_step": m_forecast.LIFT_SHARE_STEP,
    }
    data = (pos, kellogg, plan, shipments)
    candidates = [_candidate(data_dir, dev, name, swap, data) for name, swap in CANDIDATES]
    chosen = choose(candidates)
    summary = {
        "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "manufacturer": MANUFACTURER,
        "dev_end": DEV_END.isoformat(),
        "origins": [t.isoformat() for t in dev],
        "min_gain": MIN_GAIN,
        "fixed": fixed,
        "candidates": candidates,
        "chosen": chosen,
    }

    out = data_dir / "evaluation" / "tune"
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    (out / "summary.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 1 if chosen["manufacturer"] is None else 0


if __name__ == "__main__":
    sys.exit(main())
