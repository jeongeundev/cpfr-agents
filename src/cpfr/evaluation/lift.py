"""Injected promo lift recovery: plant one chain-wide promo week at a time, see who recovers it.

`python -m cpfr.evaluation.lift [data_dir]` reads only <data_dir>/raw/. For each lift in LIFTS and
each event (a quiet KELLOGG (upc, week) w with 13 weeks of history before a = w - 7 days and a
shipment week w + 7 days), it plants that single event into the raw POS with
`cpfr.data.inject.promo_lift` and estimates the lift three ways, in memory:

- retailer: ① rows (up to w) of the in-memory retailer POS -> retailer forecast baseline at a;
  observed = ① units at (upc, w).
- manufacturer: shipments (up to w + 7 days) and plan built by `cpfr.data.owners` -> manufacturer
  forecast baseline at a; observed = shipment units of week w + 7 days.
- store_level (evaluator reference, retailer-only information): per store selling at w, median
  units of its clean weeks in [a - 84 days, a]; observed and baseline summed over those stores.

Estimate = observed / baseline, error = estimate / realized_lift - 1. Writes
<data_dir>/evaluation/lift/{events.csv,summary.json} and prints the summary. Exit 0, 1 when the
retailer or manufacturer is never scored for some lift, 2 when a raw input is missing. The
organization store folders are never read or written; an exception in an event stops the command.
"""

import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from cpfr.data import owners
from cpfr.data.inject import FLAGS, eligible_weeks, promo_lift
from cpfr.evaluation.metrics import DEV_END, MIN_HISTORY_DAYS
from cpfr.manufacturer.forecast import forecast as manufacturer_forecast
from cpfr.retailer import policy
from cpfr.retailer.forecast import forecast as retailer_forecast
from cpfr.retailer.store import POS_COLUMNS

SEED = 0
LIFTS = (1.5, 3.0)
MANUFACTURER = owners.OUR_MANUFACTURER
INPUTS = ["raw/transactions.parquet", "raw/products.parquet", "raw/stores.parquet"]
METHODS = ["retailer", "manufacturer", "store_level"]
REASONS = ["no_baseline", "zero_baseline", "not_observed"]
COLUMNS = ["lift", "upc", "week_end_date", "period", "template_week", "units_before", "units_after",
           "realized_lift", *METHODS, *(f"{m}_reason" for m in METHODS)]
WEEK = pd.Timedelta(days=7)


def event_list(pos: pd.DataFrame, upcs: list[int]) -> pd.DataFrame:
    """Eligible (upc, week) pairs w with a = w - 7 days >= first raw week + MIN_HISTORY_DAYS
    and w <= last raw week - 7 days, sorted by (upc, week_end_date)."""
    first, last = pos.week_end_date.min(), pos.week_end_date.max()
    ev = eligible_weeks(pos, upcs)
    keep = (ev.week_end_date - WEEK >= first + pd.Timedelta(days=MIN_HISTORY_DAYS)) & (ev.week_end_date <= last - WEEK)
    return ev[keep].reset_index(drop=True)


def own_rows(transactions: pd.DataFrame, upcs: list[int]) -> pd.DataFrame:
    """Rows of `upcs` plus every row of the last raw week, so owners.shipments keeps its last week."""
    last = transactions.week_end_date == transactions.week_end_date.max()
    return transactions[transactions.upc.isin(upcs) | last].reset_index(drop=True)


def retailer_pos(
    transactions: pd.DataFrame, stores: pd.DataFrame, products: pd.DataFrame, upcs: list[int]
) -> pd.DataFrame:
    """What RetailerStore.pos(upcs=upcs) returns from a DB built by owners.build_retailer:
    the same left joins (a store id listed twice in stores doubles that store's rows)."""
    tx = transactions[transactions.upc.isin(upcs)]
    out = tx.merge(products[["upc", "manufacturer", "category"]], on="upc", how="left")
    seg = stores[["store_id", "seg_value_name"]].rename(columns={"store_id": "store_num", "seg_value_name": "segment"})
    out = out.merge(seg, on="store_num", how="left")
    out = out.sort_values(["upc", "week_end_date", "store_num"], kind="stable").reset_index(drop=True)
    return out[list(POS_COLUMNS)]


def retailer_inputs(pos: pd.DataFrame, products: pd.DataFrame, upc: int, week: pd.Timestamp):
    """(observed, baseline) from ① rows released to the manufacturer up to `week`; None when absent."""
    rows, _, _ = policy.compute(MANUFACTURER, policy.OWN_CHAIN, {}, products, pos[pos.week_end_date <= week])
    fc, _ = retailer_forecast(rows, [upc], week - WEEK)
    baseline = float(fc.retailer_forecast.iloc[0]) if len(fc) else None
    at = rows[(rows.upc == upc) & (rows.week_end_date == week)]
    return (int(at.units.iloc[0]) if len(at) else None), baseline


def manufacturer_inputs(transactions: pd.DataFrame, products: pd.DataFrame, upc: int, week: pd.Timestamp):
    """(observed, baseline) from shipments up to `week` + 7 days and the plan; None when absent."""
    ship = owners.shipments(products, transactions, MANUFACTURER)
    ship = ship[ship.week_end_date <= week + WEEK]
    plan = owners.promo_plan(products, transactions, MANUFACTURER)
    fc = manufacturer_forecast(ship, plan, [upc], (week - WEEK).date())
    baseline = float(fc.baseline_units.iloc[0]) if len(fc) else None
    at = ship[(ship.upc == upc) & (ship.week_end_date == week + WEEK)]
    return (int(at.units.iloc[0]) if len(at) else None), baseline


def store_level_inputs(transactions: pd.DataFrame, upc: int, week: pd.Timestamp):
    """(observed, baseline) summed over stores selling at `week` that have a clean-week median in
    [a - 84 days, a]; baseline None when no such store."""
    rows = transactions[transactions.upc == upc]
    a = week - WEEK
    hist = rows[(rows.week_end_date >= a - pd.Timedelta(days=MIN_HISTORY_DAYS)) & (rows.week_end_date <= a)]
    hist = hist[hist[FLAGS].eq(0).all(axis=1)]
    base = hist.groupby("store_num").units.median()
    sold = rows[rows.week_end_date == week].groupby("store_num").units.sum()
    stores = sold.index.intersection(base.index)
    if stores.empty:
        return (int(sold.sum()) if len(sold) else None), None
    return int(sold[stores].sum()), float(base[stores].sum())


def rate(observed, baseline) -> tuple[float | None, str | None]:
    """(estimate, None) or (None, reason); reasons in priority order no_baseline, zero_baseline, not_observed."""
    if baseline is None:
        return None, "no_baseline"
    if baseline == 0:
        return None, "zero_baseline"
    if observed is None:
        return None, "not_observed"
    return float(observed / baseline), None


def _median(values: pd.Series) -> float | None:
    return float(np.median(values)) if len(values) else None


def _metric(ev: pd.DataFrame, method: str) -> dict:
    scored = ev[ev[method].notna()]
    error = scored[method] / scored.realized_lift - 1
    return {
        "scored": int(len(scored)),
        "unscored": {r: int((ev[f"{method}_reason"] == r).sum()) for r in REASONS},
        "median_estimate": _median(scored[method]),
        "median_realized": _median(scored.realized_lift),
        "median_error": _median(error),
        "median_abs_error": _median(error.abs()),
    }


def _group(ev: pd.DataFrame) -> dict:
    return {"events": int(len(ev)), **{m: _metric(ev, m) for m in METHODS}}


def summarize(events: pd.DataFrame) -> dict:
    """by_lift block: per lift in LIFTS, overall and by period (dev / test), keys present when empty."""
    out = {}
    for lift in LIFTS:
        ev = events[events.lift == lift]
        out[str(lift)] = {
            "overall": _group(ev),
            "by_period": {p: _group(ev[ev.period == p]) for p in ("dev", "test")},
        }
    return out


def _events(transactions: pd.DataFrame, products: pd.DataFrame, stores: pd.DataFrame) -> pd.DataFrame:
    """One row per (lift, event), sorted by (lift, upc, week_end_date); unscored estimates are NaN."""
    kellogg = sorted(int(u) for u in products.upc[products.manufacturer == MANUFACTURER])
    tx = own_rows(transactions, kellogg)
    events = event_list(transactions, kellogg)
    rows = []
    for lift in LIFTS:
        for i, (upc, week) in enumerate(zip(events.upc, events.week_end_date)):
            injected, truth = promo_lift(tx, int(upc), week, lift, SEED + i)
            inputs = {
                "retailer": retailer_inputs(retailer_pos(injected, stores, products, kellogg), products, upc, week),
                "manufacturer": manufacturer_inputs(injected, products, upc, week),
                "store_level": store_level_inputs(injected, upc, week),
            }
            row = {
                "lift": lift, "upc": int(upc), "week_end_date": week,
                "period": "dev" if week.date() <= DEV_END else "test",
                "template_week": truth.template_week[0], "units_before": int(truth.units_before[0]),
                "units_after": int(truth.units_after[0]), "realized_lift": float(truth.realized_lift[0]),
            }
            for m, (observed, baseline) in inputs.items():
                row[m], row[f"{m}_reason"] = rate(observed, baseline)
            rows.append(row)
    out = pd.DataFrame(rows, columns=COLUMNS).astype({m: float for m in METHODS})
    return out.sort_values(["lift", "upc", "week_end_date"], kind="stable").reset_index(drop=True)


def _write_csv(events: pd.DataFrame, path: Path) -> None:
    out = events.copy()
    for col in ("week_end_date", "template_week"):
        out[col] = pd.to_datetime(out[col]).dt.strftime("%Y-%m-%d")
    out.to_csv(path, index=False, lineterminator="\n")


def _missing(data_dir: Path) -> bool:
    """True (and each missing path on stderr) when any INPUTS file is absent."""
    missing = [name for name in INPUTS if not (data_dir / name).exists()]
    for name in missing:
        print(f"missing input: {data_dir / name}", file=sys.stderr)
    return bool(missing)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    data_dir = Path(args[0]) if args else Path("data")
    if _missing(data_dir):
        return 2

    transactions, products, stores = (pd.read_parquet(data_dir / name) for name in INPUTS)
    events = _events(transactions, products, stores)
    by_lift = summarize(events)
    summary = {
        "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "manufacturer": MANUFACTURER,
        "lifts": list(LIFTS),
        "seed": SEED,
        "events": int(len(events) // len(LIFTS)),
        "dev_end": DEV_END.isoformat(),
        "by_lift": by_lift,
    }

    out = data_dir / "evaluation" / "lift"
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(events, out / "events.csv")
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    (out / "summary.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    scored = all(by_lift[str(l)]["overall"][m]["scored"] for l in LIFTS for m in ("retailer", "manufacturer"))
    return 0 if scored else 1


if __name__ == "__main__":
    sys.exit(main())
