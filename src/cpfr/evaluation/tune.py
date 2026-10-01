"""Continuous-lift tuning command: score each manufacturer lift candidate on the dev-period origins only.

`python -m cpfr.evaluation.tune [data_dir]` runs every origin with as_of <= DEV_END once per
(lift_model, lift_intercept) candidate in CANDIDATES: the current kinds lift first, then the three
continuous-lift formulas with one pooled intercept, then the same three with one intercept per UPC.
During each run only, the manufacturer module's LIFT_MODEL (and LIFT_INTERCEPT when the candidate's
is not None) is swapped in, then restored even on an exception. Every other forecast constant of both
organizations is left alone; the values in use are reported as `fixed`. Test-period origins are never
run. Inside the same swap, each candidate counts its scored promotion cells by lift source
(`regression_cells`: the fit's lift, `fallback_cells`: the kinds lift) with the manufacturer's
`lift_sources` on the whole shipment and plan files at each origin.

The choice keeps kinds unless a formula's dev pooled WAPE of the manufacturer forecast is at least
MIN_GAIN (1 percentage point) below the kinds candidate's; among those the lowest wins, ties going
to the earlier candidate, and a null WAPE is never chosen. A null kinds WAPE makes the choice null.
Retailer and consensus errors are reported only. The summary is written to
<data_dir>/evaluation/tune/summary.json (also printed). The command does not change organization
code; a person copies `chosen` into the module. Exit 0 (kinds kept included), 1 when the choice is
null, 2 when an input file is missing.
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

CANDIDATES = (
    ("kinds", None),
    ("display", "pooled"),
    ("display_feature", "pooled"),
    ("display_feature_discount", "pooled"),
    ("display", "per_upc"),
    ("display_feature", "per_upc"),
    ("display_feature_discount", "per_upc"),
)
MIN_GAIN = 0.01


def _wape(candidate: dict) -> float | None:
    return candidate["overall"]["manufacturer"]["wape"]


def choose(candidates: list[dict]) -> dict:
    """A formula at least MIN_GAIN below kinds (the first candidate), lowest first; else kinds.

    Ties -> the earlier candidate. Null is never chosen; a null kinds WAPE gives null.
    """
    if not candidates or _wape(candidates[0]) is None:
        return {"manufacturer": None}
    limit = _wape(candidates[0]) - MIN_GAIN + 1e-12  # exactly MIN_GAIN below still qualifies
    better = [c for c in candidates[1:] if _wape(c) is not None and _wape(c) <= limit]
    best = min(better, key=_wape, default=candidates[0])  # min keeps the first tie
    return {"manufacturer": {"lift_model": best["lift_model"], "lift_intercept": best["lift_intercept"]}}


def _candidate(data_dir: Path, dev: list, model: str, intercept: str | None, data: tuple) -> dict:
    """One candidate's entry: run_origin at every dev origin and count lift sources, constants swapped."""
    pos, kellogg, plan, shipments = data
    saved = (m_forecast.LIFT_MODEL, m_forecast.LIFT_INTERCEPT)
    m_forecast.LIFT_MODEL = model
    if intercept is not None:
        m_forecast.LIFT_INTERCEPT = intercept
    try:
        results = [run_origin(data_dir, t) for t in dev]
        cells = _cells(results, pos, kellogg, plan)
        counts = _lift_counts(cells, shipments, plan, kellogg)
    finally:
        m_forecast.LIFT_MODEL, m_forecast.LIFT_INTERCEPT = saved
    scored = sum(r["status"] == "completed" for r in results)
    scores = score(cells)
    return {
        "lift_model": model,
        "lift_intercept": intercept,
        "scored_origins": scored,
        "aborted_origins": len(results) - scored,
        "cells": len(cells),
        "regression_cells": counts["regression"],
        "fallback_cells": counts["kinds"],
        "overall": scores["overall"],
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
    }
    data = (pos, kellogg, plan, shipments)
    candidates = [_candidate(data_dir, dev, model, intercept, data) for model, intercept in CANDIDATES]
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
