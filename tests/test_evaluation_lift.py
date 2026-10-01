"""The injected promo lift recovery command on synthetic raw files (no real data, no port, no key).

Unit tests check the event list, the in-memory organization inputs against the file stores built
by `cpfr.data.owners`, and each estimate by hand. The end-to-end run uses 6 stores and 20 weeks
from 2010-10-01 (week 13 is DEV_END, 2010-12-31) with flat sales, so every estimate is known.
"""

import csv
import json
import math

import numpy as np
import pandas as pd
import pytest

from cpfr.data import inject, owners
from cpfr.evaluation import lift
from cpfr.evaluation.metrics import DEV_END
from cpfr.manufacturer import forecast as m_forecast
from cpfr.retailer import forecast as retailer_forecast
from cpfr.retailer.store import POS_COLUMNS, RetailerStore


@pytest.fixture(scope="module", autouse=True)
def current_model():
    """Hand-computed baselines assume the decision 0009 model in both organizations (module scope for `run`)."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(m_forecast, "LIFT_BASE", "current")
        mp.setattr(m_forecast, "POST_PROMO", False)
        mp.setattr(m_forecast, "LEVEL_WEIGHT", 0.0)
        mp.setattr(m_forecast, "LIFT_KINDS", "two")
        mp.setattr(m_forecast, "LIFT_MODEL", "kinds")
        mp.setattr(retailer_forecast, "LEVEL_WEIGHT", 0.0)
        yield


WEEKS = pd.date_range("2010-10-01", periods=20, freq="7D")  # WEEKS[13] == DEV_END
STORES = [101, 102, 103, 104, 105, 106]
FLAGS = ["feature", "display", "tpr_only"]

COLUMNS = ["lift", "upc", "week_end_date", "period", "template_week", "units_before", "units_after",
           "realized_lift", "retailer", "manufacturer", "store_level", "retailer_reason",
           "manufacturer_reason", "store_level_reason"]
TOP_KEYS = {"created_at", "manufacturer", "lifts", "seed", "events", "dev_end", "by_lift"}
GROUP_KEYS = {"events", "retailer", "manufacturer", "store_level"}
METRIC_KEYS = {"scored", "unscored", "median_estimate", "median_realized", "median_error", "median_abs_error"}
REASONS = {"no_baseline", "zero_baseline", "not_observed"}


def _products() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "upc": [1001, 2001],
            "description": ["KELL FLAKES", "GM OS"],
            "manufacturer": ["KELLOGG", "GENERAL MI"],
            "category": ["COLD CEREAL"] * 2,
            "sub_category": ["ADULT CEREAL", "ALL FAMILY CEREAL"],
            "product_size": ["12 OZ", "12 OZ"],
        }
    )


def _stores(ids=STORES) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "store_id": list(ids),
            "store_name": [f"S{s}" for s in ids],
            "address_state_prov_code": ["OH"] * len(ids),
            "seg_value_name": ["VALUE" if i % 2 else "MAINSTREAM" for i in range(len(ids))],
        }
    )


def _row(week, store, upc, units, promo=False, **flags) -> dict:
    price = 2.4 if promo else 3.0
    return {
        "week_end_date": week, "store_num": store, "upc": upc, "units": units, "visits": units, "hhs": units,
        "spend": round(units * price, 2), "price": price, "base_price": 3.0,
        "feature": int(promo), "display": 0, "tpr_only": 0, **flags,
    }


def _tx(units, weeks=WEEKS, stores=STORES, promo_weeks=(5,), upcs=(1001,)) -> pd.DataFrame:
    """Store x upc x week rows with units(k, store); every store on feature in `promo_weeks`."""
    rows = [_row(weeks[k], s, u, units(k, s), promo=k in promo_weeks)
            for k in range(len(weeks)) for s in stores for u in upcs]
    return pd.DataFrame(rows).astype({"week_end_date": "datetime64[us]"})


def _ramp(k, s):
    return k + (s - 100)


# --- event list ----------------------------------------------------------------------------------


def test_event_list_bounds_are_inclusive():
    # first week W0, last week W19: a = w - 7 >= W0 + 84 days -> w >= W13; w <= W19 - 7 days -> w <= W18.
    tx = _tx(lambda k, s: 5, promo_weeks=())
    ev = lift.event_list(tx, [1001])
    assert list(ev.columns) == ["upc", "week_end_date"]
    assert ev.week_end_date.tolist() == list(WEEKS[13:19])
    assert (ev.upc == 1001).all()


def test_event_list_uses_quiet_weeks_with_sales_and_the_whole_raw_range():
    tx = _tx(lambda k, s: 5, promo_weeks=(15,))
    tx.loc[(tx.week_end_date == WEEKS[16]) & (tx.store_num == 101), "display"] = 1  # one store flagged
    tx.loc[tx.week_end_date == WEEKS[17], "units"] = 0  # no sales
    ev = lift.event_list(tx, [1001])
    assert ev.week_end_date.tolist() == [WEEKS[13], WEEKS[14], WEEKS[18]]
    # the raw range comes from every product: a competitor-only first week moves the lower bound.
    early = pd.DataFrame([_row(WEEKS[0] - pd.Timedelta(days=7), 101, 2001, 3)]).astype(
        {"week_end_date": "datetime64[us]"})
    ev = lift.event_list(pd.concat([early, tx], ignore_index=True), [1001])
    assert ev.week_end_date.tolist() == [WEEKS[12], WEEKS[13], WEEKS[14], WEEKS[18]]
    shifted = pd.DataFrame([_row(WEEKS[19] + pd.Timedelta(days=7), 101, 2001, 3)]).astype(
        {"week_end_date": "datetime64[us]"})
    ev = lift.event_list(pd.concat([tx, shifted], ignore_index=True), [1001])
    assert ev.week_end_date.tolist() == [WEEKS[13], WEEKS[14], WEEKS[18], WEEKS[19]]


# --- in-memory organization inputs ---------------------------------------------------------------


def _norm(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["week_end_date"] = pd.to_datetime(out.week_end_date).astype("datetime64[ns]")
    for c in ("segment", "manufacturer", "category"):
        out[c] = out[c].astype(object).where(out[c].notna(), None)
    for c in ("store_num", "upc", "units", "feature", "display", "tpr_only"):
        out[c] = out[c].astype("int64")
    for c in ("spend", "price", "base_price"):
        out[c] = out[c].astype(float)
    keys = ["upc", "week_end_date", "store_num", "segment"]
    return out.sort_values(keys, kind="stable", na_position="last").reset_index(drop=True)


def test_retailer_pos_matches_the_file_store_with_duplicated_store_ids(tmp_path):
    # store 106 appears twice in stores (two segments), store 107 is missing from stores.
    stores = pd.concat([_stores(), _stores([106]).assign(seg_value_name="UPSCALE")], ignore_index=True)
    tx = _tx(_ramp, stores=[*STORES, 107], upcs=(1001, 2001))
    tx.loc[tx.index[2], ["price", "base_price"]] = np.nan  # a KELLOGG row
    owners.build_retailer(stores, _products(), tx, tmp_path / "retailer" / "retailer.duckdb")
    expected = RetailerStore(tmp_path).pos(upcs=[1001])

    got = lift.retailer_pos(tx, stores, _products(), [1001])
    assert list(got.columns) == list(POS_COLUMNS)
    assert len(got) == len(expected) == 20 * 8  # 7 stores, store 106 doubled
    keys = ["upc", "week_end_date", "store_num"]
    assert got[keys].equals(got[keys].sort_values(keys, kind="stable"))
    pd.testing.assert_frame_equal(_norm(got), _norm(expected))


def test_own_rows_give_the_same_shipments_and_plan_as_all_rows():
    # KELLOGG stops a week before the raw end; the competitor sells in the last week.
    tx = _tx(_ramp, upcs=(1001, 2001), promo_weeks=(5, 9))
    tx = tx[~((tx.upc == 1001) & (tx.week_end_date == WEEKS[19]))].reset_index(drop=True)
    own = lift.own_rows(tx, [1001])
    assert set(own.upc) == {1001, 2001} and len(own) < len(tx)
    p = _products()
    pd.testing.assert_frame_equal(owners.shipments(p, own, "KELLOGG"), owners.shipments(p, tx, "KELLOGG"))
    pd.testing.assert_frame_equal(owners.promo_plan(p, own, "KELLOGG"), owners.promo_plan(p, tx, "KELLOGG"))
    # plain KELLOGG filtering would lose the last shipment week, which is why own_rows keeps it.
    only = tx[tx.upc == 1001]
    assert len(owners.shipments(p, only, "KELLOGG")) < len(owners.shipments(p, tx, "KELLOGG"))


# --- estimates by hand ---------------------------------------------------------------------------
# Data for the hand calculations: 18 weeks, units = k + (store - 100), every store on feature in
# week 5. Event week w = W14, so a = W13 and the 13-week window is W1..W13.

W = WEEKS[14]
A = WEEKS[13]


def test_retailer_observed_and_baseline_by_hand():
    # store 106 is doubled by the join (two segment rows), so chain units = 7k + 27.
    stores = pd.concat([_stores(), _stores([106])], ignore_index=True)
    tx = _tx(_ramp, weeks=WEEKS[:18])
    tx.loc[tx.week_end_date == WEEKS[0], "units"] = 1000  # outside the window
    pos = lift.retailer_pos(tx, stores, _products(), [1001])
    observed, baseline = lift.retailer_inputs(pos, _products(), 1001, W)
    # window weeks 1..13 without promo week 5: median k = 7.5 -> 7 * 7.5 + 27.
    assert baseline == pytest.approx(79.5)
    assert observed == 7 * 14 + 27


def test_retailer_uses_only_rows_up_to_w_and_not_the_event_week_in_the_baseline(monkeypatch):
    tx = _tx(_ramp, weeks=WEEKS[:18])
    pos = lift.retailer_pos(tx, _stores(), _products(), [1001])
    seen = []
    real = lift.policy.compute
    monkeypatch.setattr(lift.policy, "compute", lambda *a: seen.append(a[-1].week_end_date.max()) or real(*a))
    observed, baseline = lift.retailer_inputs(pos, _products(), 1001, W)
    assert seen == [W]
    assert baseline == pytest.approx(6 * 7.5 + 21) and observed == 6 * 14 + 21
    # a huge event week changes the observation only.
    bumped = pos.assign(units=pos.units.where(pos.week_end_date != W, 1000))
    assert lift.retailer_inputs(bumped, _products(), 1001, W) == (6000, baseline)


def test_retailer_not_observed_and_no_baseline():
    tx = _tx(_ramp, weeks=WEEKS[:18])
    thin = tx[~((tx.week_end_date == W) & tx.store_num.isin([101, 102]))]  # 4 stores at w: ① hides it
    pos = lift.retailer_pos(thin, _stores(), _products(), [1001])
    observed, baseline = lift.retailer_inputs(pos, _products(), 1001, W)
    assert observed is None and baseline == pytest.approx(66.0)
    assert lift.rate(observed, baseline) == (None, "not_observed")

    late = lift.retailer_pos(tx[tx.week_end_date >= W], _stores(), _products(), [1001])
    observed, baseline = lift.retailer_inputs(late, _products(), 1001, W)
    assert baseline is None and observed == 105
    assert lift.rate(observed, baseline) == (None, "no_baseline")


def test_manufacturer_observed_and_baseline_by_hand():
    tx = _tx(_ramp, weeks=WEEKS[:18])  # chain units 6k + 21
    observed, baseline = lift.manufacturer_inputs(tx, _products(), 1001, W)
    # proxies of sales weeks 1..13 without 5: ceil((6k + 21) / 12) * 12
    # = 36 36 48 48 60 72 72 84 84 96 96 108 -> median 72; shipment of W + 7 = ceil(105 / 12) * 12.
    assert baseline == pytest.approx(72.0)
    assert observed == 108


def test_manufacturer_ignores_shipments_after_w_plus_7(monkeypatch):
    tx = _tx(_ramp, weeks=WEEKS[:18])
    seen = []
    real = lift.manufacturer_forecast
    monkeypatch.setattr(lift, "manufacturer_forecast", lambda ship, *a: seen.append(ship.week_end_date.max()) or real(ship, *a))
    base = lift.manufacturer_inputs(tx, _products(), 1001, W)
    assert seen == [W + pd.Timedelta(days=7)]
    # sales after w (shipments after w + 7 days) and the event week's own sales do not move the baseline.
    later = tx.assign(units=tx.units.where(tx.week_end_date <= W, 500))
    assert lift.manufacturer_inputs(later, _products(), 1001, W) == base
    bumped = tx.assign(units=tx.units.where(tx.week_end_date != W, 100))
    assert lift.manufacturer_inputs(bumped, _products(), 1001, W) == (600, base[1])


def test_manufacturer_reasons():
    tx = _tx(_ramp, weeks=WEEKS[:18])
    # no shipment in the window: sales start at w.
    assert lift.manufacturer_inputs(tx[tx.week_end_date >= W], _products(), 1001, W)[1] is None
    # zero sales in the window -> zero shipments -> baseline 0.
    zero = tx.assign(units=tx.units.where(tx.week_end_date > A, 0))
    assert lift.manufacturer_inputs(zero, _products(), 1001, W) == (108, 0.0)
    # raw ends at w, so the shipment of w + 7 days does not exist.
    observed, baseline = lift.manufacturer_inputs(tx[tx.week_end_date <= W], _products(), 1001, W)
    assert observed is None and baseline == pytest.approx(72.0)


def test_store_level_by_hand():
    tx = _tx(_ramp, weeks=WEEKS[:18], stores=[*STORES, 107, 108])
    tx.loc[(tx.store_num == 101) & (tx.week_end_date == WEEKS[10]), "display"] = 1  # not a clean week
    tx.loc[(tx.store_num == 102) & (tx.week_end_date == WEEKS[0]), "units"] = 1000  # outside the window
    tx = tx[~((tx.store_num == 107) & (tx.week_end_date < W))]  # 107: no history -> no baseline
    tx = tx[~((tx.store_num == 108) & (tx.week_end_date == W))]  # 108: no row at w -> not counted
    observed, baseline = lift.store_level_inputs(tx, 1001, W)
    # 102..106: median of k in 1..13 without 5 = 7.5, plus (s - 100); 101: without 5 and 10 -> 7, plus 1.
    assert baseline == pytest.approx(7.5 * 5 + (2 + 3 + 4 + 5 + 6) + 8)
    assert observed == 6 * 14 + 21  # stores 101..106 at w; 107 has no baseline
    bumped = tx.assign(units=tx.units.where(tx.week_end_date != W, 50))
    assert lift.store_level_inputs(bumped, 1001, W) == (300, baseline)


def test_store_level_reasons():
    tx = _tx(_ramp, weeks=WEEKS[:18])
    observed, baseline = lift.store_level_inputs(tx[tx.week_end_date >= W], 1001, W)
    assert baseline is None and lift.rate(observed, baseline) == (None, "no_baseline")
    zero = tx.assign(units=tx.units.where(tx.week_end_date > A, 0))
    observed, baseline = lift.store_level_inputs(zero, 1001, W)
    assert baseline == 0 and lift.rate(observed, baseline) == (None, "zero_baseline")


def test_rate_and_reason_priority():
    assert lift.rate(30, 20.0) == (1.5, None)
    assert lift.rate(0, 20.0) == (0.0, None)
    assert lift.rate(None, None) == (None, "no_baseline")
    assert lift.rate(30, None) == (None, "no_baseline")
    assert lift.rate(None, 0.0) == (None, "zero_baseline")
    assert lift.rate(30, 0.0) == (None, "zero_baseline")
    assert lift.rate(None, 20.0) == (None, "not_observed")


# --- the command ---------------------------------------------------------------------------------
# Flat sales: store s sells 10 + s % 3 every week (chain 66); every store is on feature at price
# 2.4 in campaign weeks 3 and 9 (units x3). Events are W13..W18 (W13 dev, the rest test).
# lift 1.5: 12 10 11 12 10 11 -> 18 15 16 18 15 16 = 98 (16.5 rounds to 16).
# lift 3.0: -> 198. Retailer and store-level baselines 66; manufacturer baseline ceil(66/12)*12 = 72,
# observed ceil(98/12)*12 = 108 and ceil(198/12)*12 = 204.

EXPECTED = {
    1.5: {"realized": 98 / 66, "retailer": 98 / 66, "manufacturer": 108 / 72, "store_level": 98 / 66},
    3.0: {"realized": 3.0, "retailer": 3.0, "manufacturer": 204 / 72, "store_level": 3.0},
}


def _flat_raw(stores=STORES) -> pd.DataFrame:
    rows = [_row(week, s, u, (10 + s % 3) * (3 if k in (3, 9) and u == 1001 else 1), promo=k in (3, 9) and u == 1001)
            for k, week in enumerate(WEEKS) for s in stores for u in (1001, 2001)]
    return pd.DataFrame(rows).astype({"week_end_date": "datetime64[us]"})


def _build(root, raw: pd.DataFrame, stores: pd.DataFrame | None = None):
    (root / "raw").mkdir(parents=True)
    raw.to_parquet(root / "raw" / "transactions.parquet")
    _products().to_parquet(root / "raw" / "products.parquet")
    (_stores() if stores is None else stores).to_parquet(root / "raw" / "stores.parquet")
    for org in ("retailer", "manufacturer"):
        (root / org).mkdir()
        (root / org / "keep.txt").write_text("x")
    return root


def _files(data_dir) -> set:
    return {p.relative_to(data_dir) for org in ("retailer", "manufacturer") for p in (data_dir / org).rglob("*")}


def _outputs(data_dir) -> tuple[str, dict]:
    folder = data_dir / "evaluation" / "lift"
    return (folder / "events.csv").read_text(), json.loads((folder / "summary.json").read_text())


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    data_dir = _build(tmp_path_factory.mktemp("lift"), _flat_raw())
    before = _files(data_dir)
    runs = []
    for _ in range(2):
        code = lift.main([str(data_dir)])
        runs.append((code, *_outputs(data_dir)))
    return data_dir, before, runs


def test_constants():
    assert lift.LIFTS == (1.5, 3.0) and lift.SEED == 0


def test_events_file(run):
    data_dir, _, [(code, text, _), _] = run
    assert code == 0
    assert text.splitlines()[0].split(",") == COLUMNS
    rows = list(csv.DictReader(text.splitlines()))
    assert len(rows) == 2 * 6
    keys = [(float(r["lift"]), int(r["upc"]), r["week_end_date"]) for r in rows]
    weeks = [w.strftime("%Y-%m-%d") for w in WEEKS[13:19]]
    assert keys == [(l, 1001, w) for l in (1.5, 3.0) for w in weeks]
    raw = _flat_raw()
    for i, r in enumerate(rows):
        l, week = float(r["lift"]), pd.Timestamp(r["week_end_date"])
        assert r["period"] == ("dev" if week.date() <= DEV_END else "test")
        # seed = SEED + event index, the same for both lifts.
        _, truth = inject.promo_lift(raw, 1001, week, l, lift.SEED + i % 6)
        assert r["template_week"] == truth.template_week[0].strftime("%Y-%m-%d")
        assert (int(r["units_before"]), int(r["units_after"])) == (66, round(EXPECTED[l]["realized"] * 66))
        assert float(r["realized_lift"]) == pytest.approx(EXPECTED[l]["realized"])
        for m in ("retailer", "manufacturer", "store_level"):
            assert float(r[m]) == pytest.approx(EXPECTED[l][m])
            assert r[f"{m}_reason"] == ""
    assert [r["period"] for r in rows[:6]] == ["dev"] + ["test"] * 5
    assert WEEKS[13].date() == DEV_END


def test_summary(run):
    _, _, [(_, _, summary), _] = run
    assert set(summary) == TOP_KEYS
    assert summary["created_at"].endswith("+00:00") and len(summary["created_at"]) == 25
    assert (summary["manufacturer"], summary["lifts"], summary["seed"], summary["events"], summary["dev_end"]) == (
        "KELLOGG", [1.5, 3.0], 0, 6, "2010-12-31")
    assert set(summary["by_lift"]) == {"1.5", "3.0"}
    for key, l in (("1.5", 1.5), ("3.0", 3.0)):
        block = summary["by_lift"][key]
        assert set(block) == {"overall", "by_period"} and set(block["by_period"]) == {"dev", "test"}
        groups = {"overall": block["overall"], **block["by_period"]}
        assert [groups[g]["events"] for g in ("overall", "dev", "test")] == [6, 1, 5]
        for name, g in groups.items():
            assert set(g) == GROUP_KEYS
            for m in ("retailer", "manufacturer", "store_level"):
                metric = g[m]
                assert set(metric) == METRIC_KEYS
                assert metric["unscored"] == dict.fromkeys(("no_baseline", "zero_baseline", "not_observed"), 0)
                assert metric["scored"] == g["events"]
                est, real = EXPECTED[l][m], EXPECTED[l]["realized"]
                assert metric["median_estimate"] == pytest.approx(est)
                assert metric["median_realized"] == pytest.approx(real)
                assert metric["median_error"] == pytest.approx(est / real - 1)
                assert metric["median_abs_error"] == pytest.approx(abs(est / real - 1))


def test_no_traces_and_same_result_twice(run):
    data_dir, before, [(c1, csv1, s1), (c2, csv2, s2)] = run
    assert _files(data_dir) == before
    assert c1 == c2 == 0 and csv1 == csv2
    assert {k: v for k, v in s1.items() if k != "created_at"} == {k: v for k, v in s2.items() if k != "created_at"}


def test_stdout_is_the_summary(tmp_path, capsys):
    data_dir = _build(tmp_path, _flat_raw())
    assert lift.main([str(data_dir)]) == 0
    assert json.loads(capsys.readouterr().out) == _outputs(data_dir)[1]


def test_summary_medians_errors_and_reasons():
    # Two dev events and one test event for one lift, mixed scoring.
    ev = pd.DataFrame(
        {
            "lift": [1.5] * 3,
            "period": ["dev", "dev", "test"],
            "realized_lift": [1.5, 1.4, 1.2],
            "retailer": [1.8, np.nan, 0.6],
            "manufacturer": [np.nan, np.nan, np.nan],
            "store_level": [1.5, 2.1, np.nan],
            "retailer_reason": [None, "not_observed", None],
            "manufacturer_reason": ["no_baseline", "zero_baseline", "no_baseline"],
            "store_level_reason": [None, None, "zero_baseline"],
        }
    )
    got = lift.summarize(ev)
    assert set(got) == {"1.5", "3.0"}
    r = got["1.5"]["overall"]["retailer"]
    # errors: 1.8 / 1.5 - 1 = 0.2, 0.6 / 1.2 - 1 = -0.5
    assert r["scored"] == 2 and r["unscored"] == {"no_baseline": 0, "zero_baseline": 0, "not_observed": 1}
    assert r["median_estimate"] == pytest.approx(1.2)
    assert r["median_realized"] == pytest.approx(1.35)
    assert r["median_error"] == pytest.approx(-0.15)
    assert r["median_abs_error"] == pytest.approx(0.35)
    m = got["1.5"]["overall"]["manufacturer"]
    assert m["scored"] == 0 and m["unscored"] == {"no_baseline": 2, "zero_baseline": 1, "not_observed": 0}
    assert all(m[k] is None for k in ("median_estimate", "median_realized", "median_error", "median_abs_error"))
    s = got["1.5"]["by_period"]["dev"]["store_level"]
    # errors 0, 2.1 / 1.4 - 1 = 0.5
    assert s["scored"] == 2 and s["median_error"] == pytest.approx(0.25)
    assert got["1.5"]["by_period"]["test"]["events"] == 1
    empty = got["3.0"]
    assert empty["overall"]["events"] == 0 and set(empty["by_period"]) == {"dev", "test"}
    assert empty["by_period"]["test"]["retailer"]["scored"] == 0
    assert empty["by_period"]["test"]["retailer"]["median_error"] is None


def test_unscored_cells_are_blank_and_hidden_retailer_exits_1(tmp_path):
    # 4 stores: ① hides every (upc, week), so the retailer is never scored.
    data_dir = _build(tmp_path, _flat_raw(stores=STORES[:4]), _stores(STORES[:4]))
    assert lift.main([str(data_dir)]) == 1
    text, summary = _outputs(data_dir)
    rows = list(csv.DictReader(text.splitlines()))
    assert len(rows) == 12
    assert all(r["retailer"] == "" and r["retailer_reason"] == "no_baseline" for r in rows)
    assert all(r["manufacturer_reason"] == "" and r["manufacturer"] != "" for r in rows)
    overall = summary["by_lift"]["1.5"]["overall"]["retailer"]
    assert overall["scored"] == 0 and overall["unscored"]["no_baseline"] == 6


def test_no_event_exits_1_and_still_writes(tmp_path):
    raw = _flat_raw()
    data_dir = _build(tmp_path, raw[raw.week_end_date <= WEEKS[13]])  # w <= last - 7 days < first + 91 days
    assert lift.main([str(data_dir)]) == 1
    text, summary = _outputs(data_dir)
    assert text.splitlines() == [",".join(COLUMNS)]
    assert summary["events"] == 0
    for block in summary["by_lift"].values():
        for g in (block["overall"], *block["by_period"].values()):
            assert g["events"] == 0
            for m in ("retailer", "manufacturer", "store_level"):
                assert g[m]["scored"] == 0 and g[m]["median_estimate"] is None


def test_missing_input_exits_2(tmp_path, capsys):
    data_dir = _build(tmp_path, _flat_raw())
    (data_dir / "raw" / "stores.parquet").unlink()
    (data_dir / "raw" / "products.parquet").unlink()
    assert lift.main([str(data_dir)]) == 2
    err = capsys.readouterr().err.splitlines()
    assert len(err) == 2 and "products.parquet" in err[0] and "stores.parquet" in err[1]
    assert not (data_dir / "evaluation").exists()


def test_an_event_exception_stops_the_command(tmp_path, monkeypatch):
    data_dir = _build(tmp_path, _flat_raw())

    def boom(*args):
        raise RuntimeError("defect")

    monkeypatch.setattr(lift, "store_level_inputs", boom)
    with pytest.raises(RuntimeError):
        lift.main([str(data_dir)])


def test_error_column_is_estimate_over_realized_minus_one(run):
    _, _, [(_, text, summary), _] = run
    rows = [r for r in csv.DictReader(text.splitlines()) if r["lift"] == "3.0"]
    errors = [float(r["manufacturer"]) / float(r["realized_lift"]) - 1 for r in rows]
    assert summary["by_lift"]["3.0"]["overall"]["manufacturer"]["median_error"] == pytest.approx(float(np.median(errors)))
    assert math.isclose(errors[0], (204 / 72) / 3 - 1)
