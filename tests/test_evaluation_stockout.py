"""The injected stockout recovery command on synthetic raw files (no real data, no port, no key).

The raw frame is built here with real gaps (conftest fixtures have none): 26 weeks from
2010-10-01 (week 13 is DEV_END, 2010-12-31, and the first possible start week), 6 stores,
two KELLOGG cereals, one competitor cereal carrying the multi-store templates and a snack.
Units are 10 unless a test says otherwise, so estimates are known by hand.
"""

import csv
import json
import math

import numpy as np
import pandas as pd
import pytest

from cpfr.evaluation import stockout as so
from cpfr.evaluation.metrics import DEV_END

WEEKS = pd.date_range("2010-10-01", periods=26, freq="7D")  # WEEKS[13] == DEV_END
STORES = [101, 102, 103, 104, 105, 106]
MSA = {101: 1, 102: 1, 103: 2, 104: 2, 105: 3, 106: 3}
KELLOGG = [1001, 1002]
FLAGS = ["feature", "display", "tpr_only"]

COLUMNS = ["kind", "event", "store_num", "upc", "start_week", "weeks", "period", "promo", "truth",
           "chain_adjusted", "store_baseline", "reason"]
TOP_KEYS = {"created_at", "manufacturer", "seed", "low_ratio", "max_gap_weeks", "dev_end", "requested",
            "events", "by_kind", "shape"}
METRIC_KEYS = {"scored", "unscored", "truth_units", "wape", "bias", "median_error"}
SHAPE_KEYS = {"gaps", "events", "length", "stores_per_event", "prev_ratio", "msa_per_event"}
KINDS = ["single_random", "single_low", "multi"]

# (store, upc) -> week indexes with no row. Real KELLOGG gaps: (101,1001,W3,1), (102,1001,W6,2),
# (103,1002,W2,6), (101,1002,W22,1). Cereal multi-store templates on 2001: W5 {101:1, 102:3} and
# W8 {103:1, 104:1, 105:1}; W12 {105:5, 106:1} is dropped (one gap over 4 weeks); 106 at W3 is a
# single-store gap; the snack 3001 multi-store gap at W4 is not cereal.
HOLES = {
    (101, 1001): [3], (102, 1001): [6, 7], (103, 1002): [2, 3, 4, 5, 6, 7], (101, 1002): [22],
    (101, 2001): [5], (102, 2001): [5, 6, 7], (103, 2001): [8], (104, 2001): [8], (105, 2001): [8],
    (105, 2001, "b"): [12, 13, 14, 15, 16], (106, 2001): [3, 12],
    (101, 3001): [4], (102, 3001): [4],
}


def _products() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "upc": [1001, 1002, 2001, 3001],
            "description": ["KELL A", "KELL B", "GM OS", "CHIPS"],
            "manufacturer": ["KELLOGG", "KELLOGG", "GENERAL MI", "FRITO LAY"],
            "category": ["COLD CEREAL", "COLD CEREAL", "COLD CEREAL", "BAG SNACKS"],
            "sub_category": ["ADULT", "ADULT", "FAMILY", "CHIPS"],
            "product_size": ["12 OZ"] * 4,
        }
    )


def _stores() -> pd.DataFrame:
    ids = [*STORES, 106]  # 106 listed twice; the first row (msa 3) counts
    return pd.DataFrame(
        {
            "store_id": ids,
            "store_name": [f"S{s}" for s in ids],
            "address_state_prov_code": ["OH"] * len(ids),
            "msa_code": [*(MSA[s] for s in STORES), 9],
            "seg_value_name": ["VALUE", "MAINSTREAM", "UPSCALE", "VALUE", "MAINSTREAM", "UPSCALE", "VALUE"],
        }
    )


def _row(week, store, upc, units, feature=0) -> dict:
    return {
        "week_end_date": week, "store_num": store, "upc": upc, "units": units, "visits": units, "hhs": units,
        "spend": round(units * 3.0, 2), "price": 3.0, "base_price": 3.0,
        "feature": feature, "display": 0, "tpr_only": 0,
    }


def _tx() -> pd.DataFrame:
    holes = {}
    for key, ks in HOLES.items():
        holes.setdefault(key[:2], set()).update(ks)
    rows = []
    for k, w in enumerate(WEEKS):
        for s in STORES:
            for u in (1001, 1002, 2001, 3001):
                if k in holes.get((s, u), ()):
                    continue
                units = 8 if (s, u) == (105, 1002) else 10
                rows.append(_row(w, s, u, units, feature=int(u == 1001 and k == 20)))
    tx = pd.DataFrame(rows).astype({"week_end_date": "datetime64[us]"})
    at = lambda s, u, k: (tx.store_num == s) & (tx.upc == u) & (tx.week_end_date == WEEKS[k])  # noqa: E731
    tx.loc[at(102, 1001, 5), "units"] = 5  # real gap W6 has prev ratio 0.5
    tx.loc[at(104, 1001, 16), "units"] = 5  # a low site at start W17 (ratio 0.5)
    tx.loc[at(105, 1002, 18), "units"] = 6  # a low site at start W19 (ratio exactly 0.75)
    return tx


def _raw(tx=None) -> "so.Raw":
    return so.Raw(_tx() if tx is None else tx, [1001, 1002, 2001])


# --- raw gaps, prev ratio, templates -------------------------------------------------------------


def test_real_kellogg_gaps_and_prev_ratio_by_hand():
    g = _raw().gaps(KELLOGG)
    assert list(g.columns) == ["store_num", "upc", "start_week", "weeks", "prev_ratio"]
    got = list(zip(g.store_num, g.upc, g.start_week, g.weeks, g.prev_ratio))
    assert got == [
        (101, 1001, WEEKS[3], 1, 1.0),
        (102, 1001, WEEKS[6], 2, 0.5),
        (103, 1002, WEEKS[2], 6, 1.0),
        (101, 1002, WEEKS[22], 1, 1.0),
    ]


def test_prev_ratio_window_and_undefined_cases():
    tx = _tx()
    raw = _raw(tx)
    # window of p = W17 is [W4, W16]: plain units 10 except W16 = 5 -> median 10.
    assert raw.prev_ratio(104, 1001, WEEKS[16]) == 0.5
    assert raw.prev_ratio(105, 1002, WEEKS[18]) == 0.75
    # promo rows are left out of the median; p itself may be a promo row.
    assert raw.prev_ratio(101, 1001, WEEKS[20]) == 1.0
    # no plain row in the window, no window row, median 0, or no row at p -> undefined.
    assert raw.prev_ratio(101, 1001, WEEKS[0]) is None
    flagged = tx.copy()
    flagged.loc[(flagged.store_num == 106) & (flagged.upc == 1001) & (flagged.week_end_date <= WEEKS[9]), "display"] = 1
    assert so.Raw(flagged, KELLOGG).prev_ratio(106, 1001, WEEKS[10]) is None
    zero = tx.copy()
    zero.loc[(zero.store_num == 106) & (zero.upc == 1001) & (zero.week_end_date <= WEEKS[9]), "units"] = 0
    assert so.Raw(zero, KELLOGG).prev_ratio(106, 1001, WEEKS[10]) is None
    assert raw.prev_ratio(101, 1001, WEEKS[3]) is None


def test_templates_keep_cereal_multi_store_events_with_all_gaps_within_four_weeks():
    raw = _raw()
    tpl, gaps = so.templates(raw.gaps([1001, 1002, 2001]))
    assert tpl == [[(101, 1), (102, 3)], [(103, 1), (104, 1), (105, 1)]]
    assert sorted(zip(gaps.store_num, gaps.weeks)) == [(101, 1), (102, 3), (103, 1), (104, 1), (105, 1)]


# --- site conditions -----------------------------------------------------------------------------


def test_site_needs_rows_before_during_after_and_history():
    raw = _raw()
    assert raw.fits(101, 1001, WEEKS[13], 1)  # start - 7 == first week + 84 days
    assert not raw.fits(101, 1001, WEEKS[12], 1)  # too little history
    assert raw.fits(101, 1002, WEEKS[20], 1)
    assert not raw.fits(101, 1002, WEEKS[21], 1)  # no row the week after
    assert not raw.fits(101, 1002, WEEKS[23], 1)  # no row the week before
    assert not raw.fits(101, 1002, WEEKS[20], 2)  # W22, a week to delete, has no row
    assert raw.fits(101, 1002, WEEKS[23], 1) is False and raw.fits(101, 1002, WEEKS[24], 1)
    assert not raw.fits(101, 1002, WEEKS[25], 1)  # no week after the raw end
    assert not raw.fits(999, 1001, WEEKS[15], 1)


def test_single_low_accepts_ratio_up_to_low_ratio_inclusive(monkeypatch):
    raw = _raw()
    assert so.accept(raw, "single_low", 105, 1002, WEEKS[19], 1)  # ratio exactly 0.75
    assert so.accept(raw, "single_low", 104, 1001, WEEKS[17], 2)
    assert not so.accept(raw, "single_low", 101, 1001, WEEKS[15], 1)  # ratio 1.0
    assert so.accept(raw, "single_random", 101, 1001, WEEKS[15], 1)
    monkeypatch.setattr(so, "LOW_RATIO", 0.74)
    assert not so.accept(raw, "single_low", 105, 1002, WEEKS[19], 1)
    # undefined ratio: all window rows on promotion.
    tx = _tx()
    tx.loc[(tx.store_num == 106) & (tx.upc == 1001), "display"] = 1
    assert not so.accept(so.Raw(tx, KELLOGG), "single_low", 106, 1001, WEEKS[15], 1)
    assert so.accept(so.Raw(tx, KELLOGG), "single_random", 106, 1001, WEEKS[15], 1)


# --- drawing -------------------------------------------------------------------------------------


def _draw(raw=None, n=None, max_draws=2000, monkeypatch=None, seed=0):
    raw = raw or _raw()
    tpl, _ = so.templates(raw.gaps([1001, 1002, 2001]))
    lengths = sorted(raw.gaps(KELLOGG).query("weeks <= 4").weeks.tolist())
    if monkeypatch is not None:
        monkeypatch.setattr(so, "MAX_DRAWS", max_draws)
        if n is not None:
            monkeypatch.setattr(so, "EVENTS", n)
    return so.draw(raw, KELLOGG, lengths, tpl, np.random.default_rng(seed))


def _cells(ev):
    return {(s, ev["upc"], ev["start_week"] + pd.Timedelta(days=7 * k)) for s, n in ev["runs"] for k in range(n)}


def test_draw_meets_every_condition_and_never_overlaps_within_a_kind(monkeypatch):
    n = {"single_random": 20, "single_low": 5, "multi": 6}
    events = _draw(n=n, monkeypatch=monkeypatch)
    raw = _raw()
    made = {k: [e for e in events if e["kind"] == k] for k in KINDS}
    assert len(made["single_random"]) == 20 and len(made["multi"]) == 6
    assert len(made["single_low"]) == 2  # only two low sites; the kind stops after MAX_DRAWS
    for kind, evs in made.items():
        assert [e["event"] for e in evs] == list(range(len(evs)))
        seen = set()
        for e in evs:
            assert e["upc"] in KELLOGG
            for s, weeks in e["runs"]:
                assert so.accept(raw, kind, s, e["upc"], e["start_week"], weeks)
            assert not (_cells(e) & seen)
            seen |= _cells(e)
    assert all(len(e["runs"]) == 1 and e["runs"][0][1] in (1, 2) for e in made["single_random"])
    assert {(e["runs"][0][0], e["upc"], e["start_week"]) for e in made["single_low"]} == {
        (104, 1001, WEEKS[17]), (105, 1002, WEEKS[19])}
    tpl = {101: 1, 102: 3, 103: 1, 104: 1, 105: 1}
    for e in made["multi"]:
        stores = [s for s, _ in e["runs"]]
        assert len(stores) >= 2 and (set(stores) <= {101, 102} or set(stores) <= {103, 104, 105})
        assert all(weeks == tpl[s] for s, weeks in e["runs"])


def test_same_seed_same_events(monkeypatch):
    n = {"single_random": 8, "single_low": 1, "multi": 3}
    assert _draw(n=n, monkeypatch=monkeypatch) == _draw(n=n, monkeypatch=monkeypatch)
    assert _draw(n=n, monkeypatch=monkeypatch) != _draw(n=n, monkeypatch=monkeypatch, seed=1)


def test_multi_drops_unfit_template_stores_and_redraws_below_two(monkeypatch):
    raw = _raw()
    monkeypatch.setattr(so, "MAX_DRAWS", 200)
    rng = np.random.default_rng(0)
    # store 999 never fits: a template left with one store is never accepted.
    assert so.draw_one("multi", raw, KELLOGG, [1], [[(101, 1), (999, 1)]], rng, set()) is None
    got = so.draw_one("multi", raw, KELLOGG, [1], [[(101, 1), (999, 1)], [(101, 2), (102, 1), (999, 1)]], rng, set())
    assert got is not None and got["runs"] == [(101, 2), (102, 1)]
    # a cell already taken by the kind forces a redraw.
    taken = {(101, got["upc"], got["start_week"])}
    again = so.draw_one("multi", raw, [got["upc"]], [1], [[(101, 2), (102, 1)]], np.random.default_rng(0), taken)
    assert again is not None and not (_cells(again) & taken)


def test_kind_without_lengths_or_templates_makes_nothing(monkeypatch):
    monkeypatch.setattr(so, "MAX_DRAWS", 50)
    assert so.draw(_raw(), KELLOGG, [], [], np.random.default_rng(0)) == []


# --- scoring -------------------------------------------------------------------------------------


def test_score_event_by_hand():
    tx = _tx()
    # other stores sell double at W14: chain ratio 2.0 there, 1.0 at W15.
    tx.loc[(tx.upc == 1001) & (tx.week_end_date == WEEKS[14]) & (tx.store_num != 101), "units"] = 20
    tx.loc[(tx.upc == 1001) & (tx.week_end_date == WEEKS[15]) & (tx.store_num == 101), "feature"] = 1
    ev = {"kind": "single_random", "event": 0, "upc": 1001, "start_week": WEEKS[14], "runs": [(101, 2)]}
    rows = so.score_event(tx[tx.upc.isin(KELLOGG)], _stores(), _products(), KELLOGG, ev)
    assert rows == [{
        "kind": "single_random", "event": 0, "store_num": 101, "upc": 1001, "start_week": WEEKS[14], "weeks": 2,
        "period": "test", "promo": "promo", "truth": 20, "chain_adjusted": 30.0, "store_baseline": 20.0,
        "reason": None,
    }]


def test_score_event_stops_when_a_planted_cell_is_not_a_candidate(monkeypatch):
    monkeypatch.setattr(so, "estimate", lambda pos, upcs, as_of: pd.DataFrame(
        columns=["store_num", "upc", "week_end_date", "weeks_missing", "baseline", "chain_ratio", "estimate"]))
    ev = {"kind": "single_random", "event": 0, "upc": 1001, "start_week": WEEKS[14], "runs": [(101, 1)]}
    with pytest.raises(RuntimeError):
        so.score_event(_tx(), _stores(), _products(), KELLOGG, ev)


def test_estimate_gets_the_latest_deleted_week(monkeypatch):
    seen = []
    real = so.estimate
    monkeypatch.setattr(so, "estimate", lambda pos, upcs, as_of: seen.append(pd.Timestamp(as_of)) or real(pos, upcs, as_of))
    ev = {"kind": "multi", "event": 0, "upc": 1001, "start_week": WEEKS[14], "runs": [(102, 1), (103, 3)]}
    rows = so.score_event(_tx(), _stores(), _products(), KELLOGG, ev)
    assert seen == [WEEKS[16]]
    assert [(r["store_num"], r["weeks"], r["truth"]) for r in rows] == [(102, 1, 10), (103, 3, 30)]


def _gap(kind, event, store, truth, est, base=None, start=WEEKS[14], promo="regular"):
    base = est if base is None else base
    return {"kind": kind, "event": event, "store_num": store, "upc": 1001, "start_week": start, "weeks": 1,
            "period": so.period(start), "promo": promo, "truth": truth,
            "chain_adjusted": est, "store_baseline": base, "reason": None if not math.isnan(est) else "no_baseline"}


def test_period_boundary():
    assert so.period(pd.Timestamp(DEV_END)) == "dev"
    assert so.period(pd.Timestamp(DEV_END) + pd.Timedelta(days=7)) == "test"


def test_summarize_by_hand():
    nan = float("nan")
    gaps = pd.DataFrame([
        _gap("single_random", 0, 101, 10, 12.0, 10.0, start=WEEKS[13]),
        _gap("single_random", 1, 102, 20, 15.0, 20.0, promo="promo"),
        _gap("single_random", 2, 103, 0, 2.0, 1.0),  # truth 0: in wape/bias, not in median_error
        _gap("single_random", 3, 104, 5, nan, nan),  # no baseline
        _gap("multi", 0, 101, 10, 8.0),
        _gap("multi", 0, 102, 10, 14.0),
        _gap("multi", 1, 103, 10, 10.0),
        _gap("multi", 1, 104, 4, nan),  # the whole event 1 is unscored
    ])
    by = so.summarize(gaps)
    assert list(by) == KINDS

    r = by["single_random"]["gap"]
    assert r["overall"]["count"] == 4
    ca = r["overall"]["chain_adjusted"]
    assert ca["scored"] == 3 and ca["unscored"] == {"no_baseline": 1} and ca["truth_units"] == 30
    assert ca["wape"] == pytest.approx((2 + 5 + 2) / 30) and ca["bias"] == pytest.approx((2 - 5 + 2) / 30)
    assert ca["median_error"] == pytest.approx(np.median([0.2, -0.25]))
    sb = r["overall"]["store_baseline"]
    assert sb["wape"] == pytest.approx(1 / 30) and sb["median_error"] == pytest.approx(0.0)
    assert r["by_period"]["dev"]["count"] == 1 and r["by_period"]["test"]["count"] == 3
    assert r["by_period"]["dev"]["chain_adjusted"]["wape"] == pytest.approx(0.2)
    assert r["by_promo"]["promo"]["count"] == 1 and r["by_promo"]["regular"]["count"] == 3
    assert r["by_promo"]["promo"]["chain_adjusted"]["bias"] == pytest.approx(-0.25)
    # a single-store event is its gap.
    assert by["single_random"]["event"]["overall"] == {**r["overall"]}

    m = by["multi"]
    assert m["gap"]["overall"]["chain_adjusted"]["scored"] == 3
    ev = m["event"]["overall"]
    assert ev["count"] == 2 and ev["chain_adjusted"]["scored"] == 1
    assert ev["chain_adjusted"]["unscored"] == {"no_baseline": 1}
    assert ev["chain_adjusted"]["truth_units"] == 20
    assert ev["chain_adjusted"]["wape"] == pytest.approx(2 / 20) and ev["chain_adjusted"]["bias"] == pytest.approx(2 / 20)
    assert set(m["event"]) == {"overall", "by_period"}
    assert m["event"]["by_period"]["dev"]["count"] == 0

    # a kind with no event: keys present, metrics null.
    low = by["single_low"]
    assert low["gap"]["overall"]["count"] == 0
    empty = low["gap"]["by_promo"]["promo"]["chain_adjusted"]
    assert empty == {"scored": 0, "unscored": {"no_baseline": 0}, "truth_units": None, "wape": None, "bias": None,
                     "median_error": None}


def test_summarize_zero_truth_gives_null_wape_and_bias():
    gaps = pd.DataFrame([_gap("single_low", 0, 101, 0, 3.0)])
    ca = so.summarize(gaps)["single_low"]["gap"]["overall"]["chain_adjusted"]
    assert ca["scored"] == 1 and ca["truth_units"] == 0
    assert ca["wape"] is None and ca["bias"] is None and ca["median_error"] is None


# --- shape ---------------------------------------------------------------------------------------


def test_shape_group_by_hand():
    msa = so.msa_map(_stores())
    assert msa[106] == 3
    gaps = pd.DataFrame({
        "event": [0, 0, 0, 1, 2, 2, 2, 2, 2, 2],
        "store_num": [101, 102, 103, 104, 101, 102, 103, 104, 105, 106],
        "weeks": [1, 2, 3, 4, 5, 9, 1, 1, 1, 1],
        "prev_ratio": [0.5, 1.0, None, 0.25, 1.0, None, None, None, None, None],
    })
    got = so.shape_group(gaps, msa)
    assert set(got) == SHAPE_KEYS
    assert got["gaps"] == 10 and got["events"] == 3
    assert got["length"] == {"1": 5, "2": 1, "3": 1, "4": 1, "5+": 2}
    assert got["stores_per_event"] == {"1": 1, "2": 0, "3": 1, "4": 0, "5": 0, "6+": 1}
    assert got["prev_ratio"] == {"count": 4, "median": 0.75, "q25": pytest.approx(0.4375), "q75": 1.0}
    assert got["msa_per_event"] == {"median": 2.0, "max": 3}  # msa per event: {1,2}, {2}, {1,2,3}
    empty = so.shape_group(gaps.iloc[:0], msa)
    assert empty["gaps"] == 0 and empty["events"] == 0
    assert empty["prev_ratio"] == {"count": 0, "median": None, "q25": None, "q75": None}
    assert empty["msa_per_event"] == {"median": None, "max": None}


# --- the command ---------------------------------------------------------------------------------

N = {"single_random": 6, "single_low": 3, "multi": 3}


def _write_raw(data_dir, tx=None):
    raw = data_dir / "raw"
    raw.mkdir(parents=True)
    (_tx() if tx is None else tx).to_parquet(raw / "transactions.parquet")
    _products().to_parquet(raw / "products.parquet")
    _stores().to_parquet(raw / "stores.parquet")
    for org in ("retailer", "manufacturer"):
        (data_dir / org).mkdir()
        (data_dir / org / "keep.txt").write_text("x")


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(so, "EVENTS", N)
    monkeypatch.setattr(so, "MAX_DRAWS", 2000)
    _write_raw(tmp_path)
    code = so.main([str(tmp_path)])
    out = capsys.readouterr().out
    return tmp_path, code, out


def test_constants():
    assert (so.SEED, so.LOW_RATIO, so.MAX_DRAWS) == (0, 0.75, 10000)
    assert so.EVENTS == {"single_random": 200, "single_low": 200, "multi": 100}
    from cpfr.retailer.stockout import MAX_GAP_WEEKS
    assert so.MAX_GAP_WEEKS is MAX_GAP_WEEKS


def test_summary(run):
    data_dir, code, out = run
    assert code == 0
    text = (data_dir / "evaluation" / "stockout" / "summary.json").read_text()
    summary = json.loads(text)
    assert json.loads(out) == summary
    assert set(summary) == TOP_KEYS
    assert summary["manufacturer"] == "KELLOGG" and summary["seed"] == 0 and summary["low_ratio"] == 0.75
    assert summary["max_gap_weeks"] == 4 and summary["dev_end"] == "2010-12-31"
    assert summary["requested"] == N
    assert summary["events"] == {"single_random": 6, "single_low": 2, "multi": 3}
    assert list(summary["by_kind"]) == KINDS
    for block in summary["by_kind"].values():
        assert set(block) == {"gap", "event"}
        assert set(block["gap"]) == {"overall", "by_period", "by_promo"}
        assert set(block["event"]) == {"overall", "by_period"}
        groups = [block["gap"]["overall"], *block["gap"]["by_period"].values(), *block["gap"]["by_promo"].values(),
                  block["event"]["overall"], *block["event"]["by_period"].values()]
        assert set(block["gap"]["by_period"]) == set(block["event"]["by_period"]) == {"dev", "test"}
        assert set(block["gap"]["by_promo"]) == {"promo", "regular"}
        for g in groups:
            assert set(g) == {"count", "chain_adjusted", "store_baseline"}
            for m in ("chain_adjusted", "store_baseline"):
                assert set(g[m]) == METRIC_KEYS and set(g[m]["unscored"]) == {"no_baseline"}
                assert g["count"] == g[m]["scored"] + g[m]["unscored"]["no_baseline"]
    for kind, n in summary["events"].items():
        assert summary["by_kind"][kind]["event"]["overall"]["count"] == n
    shape = summary["shape"]
    assert list(shape) == ["real_kellogg", "real_cereal_multi", *KINDS]
    assert all(set(g) == SHAPE_KEYS for g in shape.values())
    assert shape["real_kellogg"]["gaps"] == 4 and shape["real_kellogg"]["events"] == 4
    assert shape["real_kellogg"]["length"] == {"1": 2, "2": 1, "3": 0, "4": 0, "5+": 1}
    assert shape["real_kellogg"]["prev_ratio"] == {"count": 4, "median": 1.0, "q25": 0.875, "q75": 1.0}
    assert shape["real_cereal_multi"]["events"] == 2 and shape["real_cereal_multi"]["gaps"] == 5
    assert shape["real_cereal_multi"]["msa_per_event"] == {"median": 1.5, "max": 2}
    assert shape["single_low"]["prev_ratio"]["count"] == 2 and shape["single_low"]["prev_ratio"]["q75"] <= 0.75


def test_gaps_file(run):
    data_dir, _, _ = run
    text = (data_dir / "evaluation" / "stockout" / "gaps.csv").read_text()
    assert text.splitlines()[0].split(",") == COLUMNS
    rows = list(csv.DictReader(text.splitlines()))
    keys = [(r["kind"], int(r["event"]), int(r["store_num"])) for r in rows]
    assert keys == sorted(keys)
    summary = json.loads((data_dir / "evaluation" / "stockout" / "summary.json").read_text())
    assert len(rows) == sum(summary["by_kind"][k]["gap"]["overall"]["count"] for k in KINDS)
    for r in rows:
        assert r["kind"] in KINDS and r["period"] in ("dev", "test") and r["promo"] in ("promo", "regular")
        assert len(r["start_week"]) == 10 and pd.Timestamp(r["start_week"]) >= WEEKS[13]
        assert r["reason"] == "" and float(r["chain_adjusted"]) >= 0 and float(r["store_baseline"]) >= 0
        assert int(r["truth"]) > 0 and int(r["weeks"]) >= 1


def test_blank_cells_when_unscored(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(so, "EVENTS", {"single_random": 1, "single_low": 0, "multi": 0})
    real = so.estimate
    monkeypatch.setattr(so, "estimate", lambda *a: real(*a).assign(baseline=np.nan, estimate=np.nan))
    _write_raw(tmp_path)
    assert so.main([str(tmp_path)]) == 1
    capsys.readouterr()
    rows = list(csv.DictReader((tmp_path / "evaluation" / "stockout" / "gaps.csv").read_text().splitlines()))
    assert len(rows) == 1
    assert rows[0]["chain_adjusted"] == "" and rows[0]["store_baseline"] == "" and rows[0]["reason"] == "no_baseline"


def test_no_traces_and_same_result_twice(run, monkeypatch, capsys):
    data_dir, _, _ = run
    folder = data_dir / "evaluation" / "stockout"
    assert sorted(p.name for p in folder.iterdir()) == ["gaps.csv", "summary.json"]
    for org in ("retailer", "manufacturer"):
        assert [p.name for p in (data_dir / org).rglob("*")] == ["keep.txt"]
    first_csv, first = (folder / "gaps.csv").read_text(), json.loads((folder / "summary.json").read_text())
    assert so.main([str(data_dir)]) == 0
    capsys.readouterr()
    second = json.loads((folder / "summary.json").read_text())
    first.pop("created_at"), second.pop("created_at")
    assert first == second and (folder / "gaps.csv").read_text() == first_csv


def test_exit_1_when_no_event_can_be_made(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(so, "MAX_DRAWS", 50)
    tx = _tx()
    tx = tx[tx.upc == 3001]  # no cereal at all: no lengths, no templates
    _write_raw(tmp_path, tx)
    assert so.main([str(tmp_path)]) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["events"] == {"single_random": 0, "single_low": 0, "multi": 0}
    ca = summary["by_kind"]["multi"]["gap"]["overall"]["chain_adjusted"]
    assert ca["scored"] == 0 and ca["wape"] is None and ca["truth_units"] is None


def test_exit_2_for_each_missing_input(tmp_path, capsys):
    assert so.main([str(tmp_path)]) == 2
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 3 and all(line.startswith("missing input:") for line in err)
    assert not (tmp_path / "evaluation").exists()


def test_an_event_exception_stops_the_command(tmp_path, monkeypatch):
    monkeypatch.setattr(so, "EVENTS", N)
    monkeypatch.setattr(so, "MAX_DRAWS", 2000)
    monkeypatch.setattr(so, "estimate", lambda *a: (_ for _ in ()).throw(ValueError("boom")))
    _write_raw(tmp_path)
    with pytest.raises(ValueError):
        so.main([str(tmp_path)])
    assert not (tmp_path / "evaluation" / "stockout" / "summary.json").exists()
