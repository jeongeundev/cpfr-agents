"""Baseline-weeks tuning command: score each candidate N on the dev-period origins only.

`python -m cpfr.evaluation.tune [data_dir]` runs every origin with as_of <= DEV_END once per
candidate N, with BASELINE_WEEKS of both organizations' forecast modules set to N only during
those runs, and writes <data_dir>/evaluation/tune/summary.json (also printed). Test-period
origins are never run. Each organization's N is the one with the lowest dev pooled WAPE of its
own forecast (ties -> larger N). The command does not change organization code; a person copies
`chosen` into the modules. Exit 0, 1 when either choice is null, 2 when an input file is missing.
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

CANDIDATES = (3, 5, 8, 13)
ORGS = ("retailer", "manufacturer")


def choose(candidates: list[dict]) -> dict:
    """{org: N} with the lowest overall[org].wape per org; ties -> larger N; null WAPE never chosen."""
    out = {}
    for org in ORGS:
        scored = [c for c in candidates if c["overall"][org]["wape"] is not None]
        best = min(scored, key=lambda c: (c["overall"][org]["wape"], -c["baseline_weeks"]), default=None)
        out[org] = None if best is None else best["baseline_weeks"]
    return out


def _run(data_dir: Path, dev: list, n: int) -> list[dict]:
    """run_origin at every dev origin with both BASELINE_WEEKS set to n, restored afterwards."""
    saved = r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS
    r_forecast.BASELINE_WEEKS = m_forecast.BASELINE_WEEKS = n
    try:
        return [run_origin(data_dir, t) for t in dev]
    finally:
        r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS = saved


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    data_dir = Path(args[0]) if args else Path("data")
    if _missing(data_dir):
        return 2

    pos, kellogg, plan = _load(data_dir)
    dev = [t for t in origins(pos) if t <= DEV_END]
    candidates = []
    for n in CANDIDATES:
        results = _run(data_dir, dev, n)
        cells = _cells(results, pos, kellogg, plan)
        scored = sum(r["status"] == "completed" for r in results)
        scores = score(cells)
        candidates.append({
            "baseline_weeks": n,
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
