"""Multi-origin backtest command: run consensus at every origin, score the saved cells, write results.

`python -m cpfr.evaluation.backtest [data_dir]` writes <data_dir>/evaluation/backtest/{cells.csv,
summary.json} and prints the summary. cells.csv carries per-cell `promo` and `promo_kind`; the
summary holds the `score` groups, `by_promo_kind` included, and `lift_sources`: how many scored
promotion cells took the manufacturer's continuous-lift fit ("regression"), the kinds lift ("kinds")
or the kinds lift for a price week under LIFT_PRICE "kinds" ("price"), counted by calling the manufacturer's `lift_sources` per origin on the whole shipment and
plan files. Exit 0 when at least one origin is scored, 1 when none is, 2 when an input file is
missing. Only chain-level cell values and aggregates are written.
"""

import datetime as dt
import json
import sys
from pathlib import Path

import pandas as pd

from cpfr.evaluation.metrics import (
    STEP_DAYS,
    actual_at,
    actuals,
    is_promo,
    origins,
    promo_kind,
    score,
    shipment_rounding,
)
from cpfr.evaluation.runner import MANUFACTURER, MANUFACTURER_FILES, run_origin
from cpfr.manufacturer.forecast import lift_sources
from cpfr.retailer.forecast import HORIZON_WEEKS

STEP_WEEKS = STEP_DAYS // 7
RAW = "raw/transactions.parquet"
INPUTS = [RAW, "retailer/retailer.duckdb", *(f"manufacturer/{name}" for name in MANUFACTURER_FILES)]
COLUMNS = ["as_of", "upc", "week_end_date", "actual", "retailer", "manufacturer", "consensus", "naive",
           "source", "flagged", "promo", "promo_kind"]


def _cells(results: list[dict], pos: pd.DataFrame, kellogg: list[int], plan: pd.DataFrame) -> pd.DataFrame:
    """cells.csv rows (before formatting) for the completed origins, sorted by (as_of, upc, week)."""
    rows = [
        {"as_of": r["as_of"], "upc": int(c["upc"]), "week_end_date": c["week_end_date"],
         "retailer": float(c["retailer_forecast"]), "manufacturer": float(c["manufacturer_forecast"]),
         "consensus": float(c["consensus"]), "source": c["source"], "flagged": bool(c["flagged"])}
        for r in results if r["status"] == "completed" for c in r["cells"]
    ]
    cells = pd.DataFrame(rows, columns=["as_of", "upc", "week_end_date", "retailer", "manufacturer",
                                        "consensus", "source", "flagged"])
    cells = cells.sort_values(["as_of", "upc", "week_end_date"], kind="stable").reset_index(drop=True)
    actual = actuals(pos, kellogg)
    cells["actual"] = actual_at(actual, cells)
    cells["naive"] = actual_at(actual, pd.DataFrame({"upc": cells.upc, "week_end_date": cells.as_of}))
    cells["promo"] = is_promo(plan, cells)
    cells["promo_kind"] = promo_kind(plan, cells)
    return cells[COLUMNS]


def _lift_counts(cells: pd.DataFrame, shipments: pd.DataFrame, plan: pd.DataFrame, kellogg: list[int]) -> dict:
    """{"regression": n, "kinds": n, "price": n} over the promotion cells (promo_kind != "none").

    Per origin, `lift_sources` runs on every shipment and plan row with that as_of and the KELLOGG
    UPCs, under whatever manufacturer constants are in place when this is called.
    """
    counts = {"regression": 0, "kinds": 0, "price": 0}
    promo = cells[cells.promo_kind != "none"]
    for as_of, group in promo.groupby("as_of", sort=True):
        sources = lift_sources(shipments, plan, kellogg, dt.date.fromisoformat(str(as_of)))
        keys = pd.DataFrame({"upc": group.upc.astype("int64").values,
                             "week_end_date": pd.to_datetime(group.week_end_date).values})
        found = keys.merge(sources, on=["upc", "week_end_date"], how="left").lift_source
        for name in counts:
            counts[name] += int((found == name).sum())
    return counts


def _write_csv(cells: pd.DataFrame, path: Path) -> None:
    out = cells.astype({"upc": int, "actual": int, "naive": int})
    for col in ("flagged", "promo"):
        out[col] = out[col].map({True: "true", False: "false"})
    out.to_csv(path, index=False, lineterminator="\n")


def _missing(data_dir: Path) -> bool:
    """True (and each missing path on stderr) when any INPUTS file is absent."""
    missing = [name for name in INPUTS if not (data_dir / name).exists()]
    for name in missing:
        print(f"missing input: {data_dir / name}", file=sys.stderr)
    return bool(missing)


def _load(data_dir: Path) -> tuple[pd.DataFrame, list[int], pd.DataFrame]:
    """(raw pos, sorted KELLOGG UPCs, promo plan) for scoring."""
    pos = pd.read_parquet(data_dir / RAW, columns=["week_end_date", "upc", "units"])
    manufacturer = data_dir / "manufacturer"
    kellogg = sorted(int(u) for u in pd.read_parquet(manufacturer / "products.parquet").upc)
    plan = pd.read_parquet(manufacturer / "promo_plan.parquet")
    return pos, kellogg, plan


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    data_dir = Path(args[0]) if args else Path("data")
    if _missing(data_dir):
        return 2

    pos, kellogg, plan = _load(data_dir)
    shipments = pd.read_parquet(data_dir / "manufacturer" / "shipments.parquet")

    results = [run_origin(data_dir, t) for t in origins(pos)]
    cells = _cells(results, pos, kellogg, plan)
    scored = sum(r["status"] == "completed" for r in results)
    summary = {
        "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "manufacturer": MANUFACTURER,
        "horizon_weeks": HORIZON_WEEKS,
        "step_weeks": STEP_WEEKS,
        "origins": [
            {"as_of": r["as_of"], "status": r["status"], "reason": r["reason"],
             "delivered": r["delivered"], "cells": len(r["cells"])}
            for r in results
        ],
        "scored_origins": scored,
        "aborted_origins": len(results) - scored,
        "cells": len(cells),
        **score(cells),
        "shipment_rounding": shipment_rounding(shipments, actuals(pos, kellogg)),
        "lift_sources": _lift_counts(cells, shipments, plan, kellogg),
    }

    out = data_dir / "evaluation" / "backtest"
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(cells, out / "cells.csv")
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    (out / "summary.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if scored else 1


if __name__ == "__main__":
    sys.exit(main())
