"""Forecast-switch tuning command: score each grid candidate on the dev-period origins only.

`python -m cpfr.evaluation.tune [data_dir]` runs every origin with as_of <= DEV_END once per
manufacturer candidate (lift_base, post_promo, level_weight) in CANDIDATES (20, in order lift_base
current -> per_week, post_promo False -> True, level_weight ascending). During each run only, the
manufacturer module's LIFT_BASE, POST_PROMO and LEVEL_WEIGHT and the retailer module's
LEVEL_WEIGHT (= the candidate's level_weight) are swapped in, then restored even on an exception.
BASELINE_WEEKS is left alone. The retailer forecast ignores the manufacturer switches, so a
retailer α is scored from the first run with that α. Test-period origins are never run.

Each organization's choice is the candidate with the lowest dev pooled WAPE of its own forecast;
ties go to the fewest changes from the current model (lift_base != current, post_promo on,
level_weight != 0), then the smaller level_weight, then current before per_week. Consensus error
is reported only. `by_method` gives each switch value's best WAPE. The summary is written to
<data_dir>/evaluation/tune/summary.json (also printed). The command does not change organization
code; a person copies `chosen` into the modules. Exit 0, 1 when either choice is null, 2 when an
input file is missing.
"""

import datetime as dt
import json
import sys
from pathlib import Path

import cpfr.manufacturer.forecast as m_forecast
import cpfr.retailer.forecast as r_forecast
from cpfr.evaluation.backtest import _cells, _load, _missing
from cpfr.evaluation.metrics import DEV_END, origins, score
from cpfr.evaluation.runner import MANUFACTURER, run_origin

LIFT_BASES = ("current", "per_week")
POST_PROMOS = (False, True)
LEVEL_WEIGHTS = (0.0, 0.25, 0.5, 0.75, 1.0)
CANDIDATES = tuple((b, p, a) for b in LIFT_BASES for p in POST_PROMOS for a in LEVEL_WEIGHTS)


def _changes(c: dict) -> tuple:
    """Tie-break key: changes from the current model, then level_weight, then current first."""
    n = (c["lift_base"] != "current") + c["post_promo"] + (c["level_weight"] != 0)
    return n, c["level_weight"], c["lift_base"] != "current"


def _wape(c: dict, org: str):
    return c["overall"][org]["wape"]


def _retailer_runs(candidates: list[dict]) -> list[dict]:
    """The first candidate of each level_weight: the retailer's score for that α."""
    first = {}
    for c in candidates:
        first.setdefault(c["level_weight"], c)
    return list(first.values())


def _best(candidates: list[dict], org: str) -> dict | None:
    scored = [c for c in candidates if _wape(c, org) is not None]
    return min(scored, key=lambda c: (_wape(c, org), *_changes(c)), default=None)


def choose(candidates: list[dict]) -> dict:
    """Lowest own dev WAPE per org; ties -> fewest changes, smaller α, current. Null never chosen."""
    r = _best(_retailer_runs(candidates), "retailer")
    m = _best(candidates, "manufacturer")
    return {
        "retailer": None if r is None else {"level_weight": r["level_weight"]},
        "manufacturer": None if m is None else {k: m[k] for k in ("lift_base", "post_promo", "level_weight")},
    }


def _min_wape(candidates: list[dict], org: str):
    return min((w for c in candidates if (w := _wape(c, org)) is not None), default=None)


def by_method(candidates: list[dict]) -> dict:
    """Best WAPE among the candidates holding each switch value (null when none is scored)."""
    m = "manufacturer"
    r_runs = _retailer_runs(candidates)
    return {
        m: {
            "lift_base": {b: _min_wape([c for c in candidates if c["lift_base"] == b], m) for b in LIFT_BASES},
            "post_promo": {
                str(p).lower(): _min_wape([c for c in candidates if c["post_promo"] == p], m) for p in POST_PROMOS
            },
            "level_weight": {
                str(a): _min_wape([c for c in candidates if c["level_weight"] == a], m) for a in LEVEL_WEIGHTS
            },
        },
        "retailer": {
            "level_weight": {
                str(a): _min_wape([c for c in r_runs if c["level_weight"] == a], "retailer") for a in LEVEL_WEIGHTS
            },
        },
    }


def _run(data_dir: Path, dev: list, lift_base: str, post_promo: bool, level_weight: float) -> list[dict]:
    """run_origin at every dev origin with the four switches set to the candidate, restored afterwards."""
    saved = m_forecast.LIFT_BASE, m_forecast.POST_PROMO, m_forecast.LEVEL_WEIGHT, r_forecast.LEVEL_WEIGHT
    m_forecast.LIFT_BASE, m_forecast.POST_PROMO, m_forecast.LEVEL_WEIGHT = lift_base, post_promo, level_weight
    r_forecast.LEVEL_WEIGHT = level_weight
    try:
        return [run_origin(data_dir, t) for t in dev]
    finally:
        m_forecast.LIFT_BASE, m_forecast.POST_PROMO, m_forecast.LEVEL_WEIGHT, r_forecast.LEVEL_WEIGHT = saved


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    data_dir = Path(args[0]) if args else Path("data")
    if _missing(data_dir):
        return 2

    pos, kellogg, plan = _load(data_dir)
    dev = [t for t in origins(pos) if t <= DEV_END]
    candidates = []
    for lift_base, post_promo, level_weight in CANDIDATES:
        results = _run(data_dir, dev, lift_base, post_promo, level_weight)
        cells = _cells(results, pos, kellogg, plan)
        scored = sum(r["status"] == "completed" for r in results)
        scores = score(cells)
        candidates.append({
            "lift_base": lift_base,
            "post_promo": post_promo,
            "level_weight": level_weight,
            "scored_origins": scored,
            "aborted_origins": len(results) - scored,
            "cells": len(cells),
            "overall": scores["overall"],
            "by_source": scores["by_source"],
        })
    chosen = choose(candidates)
    summary = {
        "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "manufacturer": MANUFACTURER,
        "dev_end": DEV_END.isoformat(),
        "origins": [t.isoformat() for t in dev],
        "candidates": candidates,
        "by_method": by_method(candidates),
        "chosen": chosen,
    }

    out = data_dir / "evaluation" / "tune"
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    (out / "summary.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 1 if None in chosen.values() else 0


if __name__ == "__main__":
    sys.exit(main())
