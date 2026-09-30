"""Injected stockout recovery: delete real sales rows one event at a time, see what the retailer recovers.

`python -m cpfr.evaluation.stockout [data_dir]` reads only <data_dir>/raw/. Three kinds of event
are drawn with one `np.random.default_rng(SEED)`:

- single_random: one store, a uniform (KELLOGG pair, week with a row) site, a length from the real
  KELLOGG gaps of at most MAX_GAP_WEEKS weeks.
- single_low: the same, but only sites whose previous-week sales ratio is <= LOW_RATIO.
- multi: a real multi-store COLD CEREAL gap event (all gaps <= MAX_GAP_WEEKS) copied, stores and
  per-store lengths, onto a uniform KELLOGG upc and a uniform raw week; unfit stores are dropped
  and fewer than two left means a redraw.

Every store of an event needs rows on the deleted weeks and on the weeks just before and after,
and start - 7 days >= first raw week + MIN_HISTORY_DAYS. Deleted cells never overlap within a kind.
Each event alone is planted with `cpfr.data.inject.stockout`; the retailer POS is built in memory
like `RetailerStore.pos` and `cpfr.retailer.stockout.estimate` runs at the latest deleted week.
Gaps (and event totals) are scored for `estimate` (chain_adjusted) and `baseline`
(store_baseline). Writes <data_dir>/evaluation/stockout/{gaps.csv,summary.json} and prints the
summary. Exit 0, 1 when some kind has no scored gap, 2 when a raw input is missing. The
organization store folders are never read or written; an exception in an event stops the command.
"""

import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from cpfr.data import owners
from cpfr.data.inject import FLAGS, stockout
from cpfr.evaluation.lift import INPUTS, _missing, retailer_pos
from cpfr.evaluation.metrics import DEV_END, MIN_HISTORY_DAYS
from cpfr.retailer.stockout import MAX_GAP_WEEKS, estimate

SEED = 0
LOW_RATIO = 0.75
EVENTS = {"single_random": 200, "single_low": 200, "multi": 100}
MAX_DRAWS = 10000
KINDS = ("single_random", "single_low", "multi")
MANUFACTURER = owners.OUR_MANUFACTURER
CEREAL = "COLD CEREAL"
METHODS = {"chain_adjusted": "estimate", "store_baseline": "baseline"}
COLUMNS = ["kind", "event", "store_num", "upc", "start_week", "weeks", "period", "promo", "truth",
           "chain_adjusted", "store_baseline", "reason"]
SHAPES = ("real_kellogg", "real_cereal_multi", *KINDS)
WEEK = pd.Timedelta(days=7)
RATIO_WINDOW = np.timedelta64(91, "D")
WEEK64 = np.timedelta64(7, "D")
NS = "datetime64[ns]"


def period(start: pd.Timestamp) -> str:
    return "dev" if pd.Timestamp(start).date() <= DEV_END else "test"


class Raw:
    """Weekly rows per (store, upc) of the raw transactions for `upcs`: gaps, ratios, site checks."""

    def __init__(self, transactions: pd.DataFrame, upcs: list[int]):
        weeks = pd.to_datetime(transactions.week_end_date).astype(NS)
        self.first = weeks.min()
        self.weeks = [pd.Timestamp(w) for w in np.sort(weeks.unique())]
        rows = transactions[transactions.upc.isin(upcs)].assign(week_end_date=weeks)
        rows = rows.assign(plain=rows[FLAGS].eq(0).all(axis=1)).sort_values(["store_num", "upc", "week_end_date"])
        self.pairs = {
            (int(s), int(u)): (g.week_end_date.to_numpy(dtype=NS), g.units.to_numpy(dtype=float), g.plain.to_numpy())
            for (s, u), g in rows.groupby(["store_num", "upc"], sort=True)
        }
        self._sites: dict[tuple, list] = {}
        self._rows = {k: set(v[0].astype("int64").tolist()) for k, v in self.pairs.items()}

    def sites(self, upcs: list[int]) -> list[tuple[int, int, pd.Timestamp]]:
        """Every (store, upc, week with a row) of the pairs of `upcs`, in (store, upc, week) order."""
        key = tuple(sorted(upcs))
        if key not in self._sites:
            self._sites[key] = [(s, u, pd.Timestamp(w)) for (s, u), (ws, _, _) in self.pairs.items()
                                if u in key for w in ws]
        return self._sites[key]

    def has(self, store: int, upc: int, week: pd.Timestamp) -> bool:
        return pd.Timestamp(week).as_unit("ns").value in self._rows.get((store, upc), ())

    def fits(self, store: int, upc: int, start: pd.Timestamp, weeks: int) -> bool:
        """Rows on the `weeks` weeks from `start` and on the weeks just before and after, and
        start - 7 days >= first raw week + MIN_HISTORY_DAYS."""
        start = pd.Timestamp(start)
        if start - WEEK < self.first + pd.Timedelta(days=MIN_HISTORY_DAYS):
            return False
        return all(self.has(store, upc, start + WEEK * k) for k in range(-1, weeks + 1))

    def prev_ratio(self, store: int, upc: int, p: pd.Timestamp) -> float | None:
        """Units at week p / median units of the pair's non-promotion rows in [p - 91, p - 7] days;
        None when p has no row, no such row exists or the median is 0."""
        if not self.has(store, upc, p):
            return None
        weeks, units, plain = self.pairs[(store, upc)]
        at = np.datetime64(pd.Timestamp(p).as_unit("ns"))
        i = np.searchsorted(weeks, at)
        lo = np.searchsorted(weeks, at - RATIO_WINDOW, "left")
        hi = np.searchsorted(weeks, at - WEEK64, "right")
        base = units[lo:hi][plain[lo:hi]]
        if not len(base) or np.median(base) == 0:
            return None
        return float(units[i] / np.median(base))

    def gaps(self, upcs: list[int]) -> pd.DataFrame:
        """Every run of empty weeks between a pair's first and last row, any length, with its
        previous-week ratio; sorted by (upc, start_week, store_num)."""
        out = []
        for (s, u), (weeks, _, _) in self.pairs.items():
            if u not in upcs:
                continue
            for a, b in zip(weeks[:-1], weeks[1:]):
                n = int((b - a) // np.timedelta64(7, "D")) - 1
                if n > 0:
                    p = pd.Timestamp(a)
                    out.append((s, u, p + WEEK, n, self.prev_ratio(s, u, p)))
        g = pd.DataFrame(out, columns=["store_num", "upc", "start_week", "weeks", "prev_ratio"])
        g = g.astype({"store_num": "int64", "upc": "int64", "weeks": "int64", "prev_ratio": float})
        return g.sort_values(["upc", "start_week", "store_num"], kind="stable").reset_index(drop=True)


def templates(cereal_gaps: pd.DataFrame) -> tuple[list[list[tuple[int, int]]], pd.DataFrame]:
    """Multi-store events (same upc and start week, 2+ stores, every gap <= MAX_GAP_WEEKS) as
    [(store, weeks), ...] lists, and their gaps (with an `event` column)."""
    keep = cereal_gaps.groupby(["upc", "start_week"]).weeks.transform(
        lambda w: len(w) >= 2 and w.max() <= MAX_GAP_WEEKS).astype(bool)
    gaps = cereal_gaps[keep].reset_index(drop=True)
    gaps["event"] = gaps.groupby(["upc", "start_week"], sort=True).ngroup()
    tpl = [[(int(s), int(n)) for s, n in zip(g.store_num, g.weeks)] for _, g in gaps.groupby("event", sort=True)]
    return tpl, gaps


def accept(raw: Raw, kind: str, store: int, upc: int, start: pd.Timestamp, weeks: int) -> bool:
    """Site condition of one store; single_low also needs a previous-week ratio <= LOW_RATIO."""
    if not raw.fits(store, upc, start, weeks):
        return False
    if kind == "single_low":
        ratio = raw.prev_ratio(store, upc, pd.Timestamp(start) - WEEK)
        return ratio is not None and ratio <= LOW_RATIO
    return True


def _cells(upc: int, start: pd.Timestamp, runs: list[tuple[int, int]]) -> set:
    return {(s, upc, start + WEEK * k) for s, n in runs for k in range(n)}


def draw_one(kind, raw, kellogg, lengths, tpl, rng, taken) -> dict | None:
    """One event of `kind` within MAX_DRAWS draws, or None; its cells must not be in `taken`."""
    if kind == "multi" and not (tpl and kellogg and raw.weeks):
        return None
    sites = raw.sites(kellogg) if kind != "multi" else []
    if kind != "multi" and not (sites and lengths):
        return None
    for _ in range(MAX_DRAWS):
        if kind == "multi":
            template = tpl[rng.integers(len(tpl))]
            upc = int(kellogg[rng.integers(len(kellogg))])
            start = raw.weeks[rng.integers(len(raw.weeks))]
            runs = [(s, n) for s, n in template if accept(raw, kind, s, upc, start, n)]
            if len(runs) < 2:
                continue
        else:
            store, upc, start = sites[rng.integers(len(sites))]
            weeks = int(lengths[rng.integers(len(lengths))])
            if not accept(raw, kind, store, upc, start, weeks):
                continue
            runs = [(store, weeks)]
        if _cells(upc, start, runs) & taken:
            continue
        return {"upc": upc, "start_week": start, "runs": runs}
    return None


def draw(raw: Raw, kellogg: list[int], lengths: list[int], tpl: list, rng: np.random.Generator) -> list[dict]:
    """EVENTS[kind] events per kind in KINDS order; a kind stops at its first failed event."""
    events = []
    for kind in KINDS:
        taken: set = set()
        for i in range(EVENTS[kind]):
            ev = draw_one(kind, raw, kellogg, lengths, tpl, rng, taken)
            if ev is None:
                break
            taken |= _cells(ev["upc"], ev["start_week"], ev["runs"])
            events.append({"kind": kind, "event": i, **ev})
    return events


def score_event(tx: pd.DataFrame, stores: pd.DataFrame, products: pd.DataFrame, kellogg: list[int], ev: dict) -> list[dict]:
    """Plant `ev` alone, estimate at its latest deleted week, one scored row per gap (store)."""
    upc, start = ev["upc"], pd.Timestamp(ev["start_week"])
    injected, truth = stockout(tx, upc, [(s, start, n) for s, n in ev["runs"]])
    pos = retailer_pos(injected, stores, products, kellogg)
    truth = truth.assign(week_end_date=pd.to_datetime(truth.week_end_date).astype(NS))
    est = estimate(pos, [upc], truth.week_end_date.max())
    est = est.assign(week_end_date=pd.to_datetime(est.week_end_date).astype(NS))
    cells = truth.merge(est, on=["store_num", "upc", "week_end_date"], how="left", indicator=True)
    if (cells._merge != "both").any():
        raise RuntimeError(f"planted cells are not stockout candidates in event {ev['kind']} {ev['event']}")
    rows = []
    for s, n in sorted(ev["runs"]):
        c = cells[cells.store_num == s]
        ok = bool(c.baseline.notna().all())
        rows.append({
            "kind": ev["kind"], "event": ev["event"], "store_num": int(s), "upc": int(upc), "start_week": start,
            "weeks": int(n), "period": period(start), "promo": "promo" if c.promo.any() else "regular",
            "truth": int(c.units.sum()),
            **{m: float(c[col].sum()) if ok else np.nan for m, col in METHODS.items()},
            "reason": None if ok else "no_baseline",
        })
    return rows


def _metric(truth: pd.Series, est: pd.Series) -> dict:
    ok = est.notna()
    t, e = truth[ok].astype(float), est[ok].astype(float)
    total = float(t.sum())
    pos = t > 0
    ratio = total != 0 and bool(ok.any())
    return {
        "scored": int(ok.sum()),
        "unscored": {"no_baseline": int((~ok).sum())},
        "truth_units": int(t.sum()) if ok.any() else None,
        "wape": float((e - t).abs().sum() / total) if ratio else None,
        "bias": float((e - t).sum() / total) if ratio else None,
        "median_error": float(np.median(e[pos] / t[pos] - 1)) if pos.any() else None,
    }


def _group(df: pd.DataFrame) -> dict:
    return {"count": int(len(df)), **{m: _metric(df.truth, df[m]) for m in METHODS}}


def _events_of(gaps: pd.DataFrame) -> pd.DataFrame:
    """One row per (kind, event): gap totals, unscored when any gap is."""
    rows = []
    for (kind, event), g in gaps.groupby(["kind", "event"], sort=True):
        rows.append({
            "kind": kind, "event": event, "period": g.period.iloc[0], "truth": int(g.truth.sum()),
            **{m: float(g[m].sum()) if g[m].notna().all() else np.nan for m in METHODS},
        })
    return pd.DataFrame(rows, columns=["kind", "event", "period", "truth", *METHODS])


def summarize(gaps: pd.DataFrame) -> dict:
    """by_kind block: gap (overall, by_period, by_promo) and event (overall, by_period) groups."""
    gaps = gaps.reindex(columns=COLUMNS)
    events = _events_of(gaps)
    out = {}
    for kind in KINDS:
        g, e = gaps[gaps.kind == kind], events[events.kind == kind]
        out[kind] = {
            "gap": {
                "overall": _group(g),
                "by_period": {p: _group(g[g.period == p]) for p in ("dev", "test")},
                "by_promo": {p: _group(g[g.promo == p]) for p in ("promo", "regular")},
            },
            "event": {
                "overall": _group(e),
                "by_period": {p: _group(e[e.period == p]) for p in ("dev", "test")},
            },
        }
    return out


def msa_map(stores: pd.DataFrame) -> pd.Series:
    """store_id -> msa_code, first row of a duplicated store."""
    return stores.drop_duplicates("store_id", keep="first").set_index("store_id").msa_code


def shape_group(gaps: pd.DataFrame, msa: pd.Series) -> dict:
    """Shape of gaps with columns event, store_num, weeks, prev_ratio."""
    weeks = gaps.weeks.astype(int)
    per = gaps.groupby("event").size()
    ratio = pd.to_numeric(gaps.prev_ratio, errors="coerce").dropna().to_numpy(dtype=float)
    q = (lambda x: float(np.quantile(ratio, x))) if len(ratio) else (lambda x: None)
    areas = gaps.assign(msa=gaps.store_num.map(msa)).groupby("event").msa.nunique()
    return {
        "gaps": int(len(gaps)),
        "events": int(len(per)),
        "length": {**{str(k): int((weeks == k).sum()) for k in range(1, 5)}, "5+": int((weeks >= 5).sum())},
        "stores_per_event": {**{str(k): int((per == k).sum()) for k in range(1, 6)}, "6+": int((per >= 6).sum())},
        "prev_ratio": {"count": int(len(ratio)), "median": q(0.5), "q25": q(0.25), "q75": q(0.75)},
        "msa_per_event": {"median": float(areas.median()) if len(areas) else None,
                          "max": int(areas.max()) if len(areas) else None},
    }


def _real_events(gaps: pd.DataFrame) -> pd.DataFrame:
    return gaps.assign(event=gaps.groupby(["upc", "start_week"], sort=True).ngroup())


def shape(raw: Raw, real_kellogg: pd.DataFrame, template_gaps: pd.DataFrame, planted: pd.DataFrame,
          stores: pd.DataFrame) -> dict:
    msa = msa_map(stores)
    out = {"real_kellogg": shape_group(_real_events(real_kellogg), msa),
           "real_cereal_multi": shape_group(template_gaps, msa)}
    for kind in KINDS:
        g = planted[planted.kind == kind]
        ratio = [raw.prev_ratio(s, u, w - WEEK) for s, u, w in zip(g.store_num, g.upc, g.start_week)]
        out[kind] = shape_group(g[["event", "store_num", "weeks"]].assign(prev_ratio=pd.Series(ratio, index=g.index, dtype=float)), msa)
    return out


def _write_csv(gaps: pd.DataFrame, path: Path) -> None:
    out = gaps.copy()
    out["start_week"] = pd.to_datetime(out.start_week).dt.strftime("%Y-%m-%d")
    out.to_csv(path, index=False, lineterminator="\n")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    data_dir = Path(args[0]) if args else Path("data")
    if _missing(data_dir):
        return 2

    transactions, products, stores = (pd.read_parquet(data_dir / name) for name in INPUTS)
    kellogg = sorted(int(u) for u in products.upc[products.manufacturer == MANUFACTURER])
    cereal = sorted(int(u) for u in products.upc[products.category == CEREAL])
    raw = Raw(transactions, sorted(set(kellogg) | set(cereal)))
    real_kellogg = raw.gaps(kellogg)
    tpl, template_gaps = templates(raw.gaps(cereal))
    lengths = sorted(int(n) for n in real_kellogg.weeks if n <= MAX_GAP_WEEKS)

    events = draw(raw, kellogg, lengths, tpl, np.random.default_rng(SEED))
    tx = transactions[transactions.upc.isin(kellogg)].reset_index(drop=True)
    rows = [row for ev in events for row in score_event(tx, stores, products, kellogg, ev)]
    gaps = pd.DataFrame(rows, columns=COLUMNS).astype({"chain_adjusted": float, "store_baseline": float})
    gaps = gaps.sort_values(["kind", "event", "store_num"], kind="stable").reset_index(drop=True)

    by_kind = summarize(gaps)
    summary = {
        "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "manufacturer": MANUFACTURER,
        "seed": SEED,
        "low_ratio": LOW_RATIO,
        "max_gap_weeks": MAX_GAP_WEEKS,
        "dev_end": DEV_END.isoformat(),
        "requested": {k: EVENTS[k] for k in KINDS},
        "events": {k: sum(e["kind"] == k for e in events) for k in KINDS},
        "by_kind": by_kind,
        "shape": shape(raw, real_kellogg, template_gaps, gaps, stores),
    }

    out = data_dir / "evaluation" / "stockout"
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(gaps, out / "gaps.csv")
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    (out / "summary.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if all(by_kind[k]["gap"]["overall"]["chain_adjusted"]["scored"] for k in KINDS) else 1


if __name__ == "__main__":
    sys.exit(main())
