"""Lift-kind tuning command: score each manufacturer LIFT_KINDS candidate on the dev-period origins only.

`python -m cpfr.evaluation.tune [data_dir]` runs every origin with as_of <= DEV_END once per
candidate in CANDIDATES ("two", "four", "four_pooled", in that order). During each run only, the
manufacturer module's LIFT_KINDS is swapped in, then restored even on an exception. Every other
forecast constant of both organizations is left alone; the values in use are reported as `fixed`.
Test-period origins are never run.

The choice is the candidate with the lowest dev pooled WAPE of the manufacturer forecast; ties go to
the earlier candidate (the fewer changes from the current model), and a null WAPE is never chosen.
Retailer and consensus errors are reported only. The summary is written to
<data_dir>/evaluation/tune/summary.json (also printed). The command does not change organization
code; a person copies `chosen` into the module. Exit 0, 1 when the choice is null, 2 when an input
file is missing.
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

CANDIDATES = ("two", "four", "four_pooled")


def choose(candidates: list[dict]) -> dict:
    """Lowest manufacturer dev WAPE; ties -> the earlier candidate. Null is never chosen."""
    scored = [c for c in candidates if c["overall"]["manufacturer"]["wape"] is not None]
    best = min(scored, key=lambda c: c["overall"]["manufacturer"]["wape"], default=None)  # min keeps the first tie
    return {"manufacturer": None if best is None else {"lift_kinds": best["lift_kinds"]}}


def _run(data_dir: Path, dev: list, lift_kinds: str) -> list[dict]:
    """run_origin at every dev origin with LIFT_KINDS set to the candidate, restored afterwards."""
    saved = m_forecast.LIFT_KINDS
    m_forecast.LIFT_KINDS = lift_kinds
    try:
        return [run_origin(data_dir, t) for t in dev]
    finally:
        m_forecast.LIFT_KINDS = saved


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    data_dir = Path(args[0]) if args else Path("data")
    if _missing(data_dir):
        return 2

    pos, kellogg, plan = _load(data_dir)
    dev = [t for t in origins(pos) if t <= DEV_END]
    fixed = {
        "lift_base": m_forecast.LIFT_BASE,
        "post_promo": m_forecast.POST_PROMO,
        "level_weight": m_forecast.LEVEL_WEIGHT,
        "retailer_level_weight": r_forecast.LEVEL_WEIGHT,
    }
    candidates = []
    for lift_kinds in CANDIDATES:
        results = _run(data_dir, dev, lift_kinds)
        cells = _cells(results, pos, kellogg, plan)
        scored = sum(r["status"] == "completed" for r in results)
        scores = score(cells)
        candidates.append({
            "lift_kinds": lift_kinds,
            "scored_origins": scored,
            "aborted_origins": len(results) - scored,
            "cells": len(cells),
            "overall": scores["overall"],
            "by_source": scores["by_source"],
            "by_promo_kind": scores["by_promo_kind"],
        })
    chosen = choose(candidates)
    summary = {
        "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "manufacturer": MANUFACTURER,
        "dev_end": DEV_END.isoformat(),
        "origins": [t.isoformat() for t in dev],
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
