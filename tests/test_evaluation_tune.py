"""The lift-correction tuning command on synthetic data (no key, no real data, no port).

Most tests replace `run_origin` with a fake that records the origins it is called with and the
forecast constants the organization modules hold during each call (manufacturer LIFT_PRICE,
LIFT_SMEAR, LIFT_HALF_LIFE_WEEKS and every other constant tune must leave alone, LIFT_MODEL and
LIFT_INTERCEPT included), and `lift_sources` with a fake that records the constants it sees and
labels every row of an origin "regression", "kinds" or "price". One test runs the real `run_origin`
and `lift_sources` end to end on a 2009 raw file whose two origins are both in the dev period.
"""

import json
from datetime import date

import pandas as pd
import pytest

import cpfr.manufacturer.forecast as m_forecast
import cpfr.retailer.forecast as r_forecast
from cpfr.data import owners
from cpfr.evaluation import backtest, tune
from cpfr.evaluation.metrics import DEV_END, PROMO_KINDS

STORES = [101, 102, 103, 104, 105, 106]
KELLOGG = [1001, 1002]
# name -> (LIFT_PRICE, LIFT_SMEAR, LIFT_HALF_LIFE_WEEKS)
SETTINGS = {
    "current": ("regression", False, None),
    "price_kinds": ("kinds", False, None),
    "smear": ("regression", True, None),
    "recency": ("regression", False, 52),
}
NAMES = tuple(SETTINGS)
CANDIDATES = tuple(
    (name, {"LIFT_PRICE": p, "LIFT_SMEAR": s, "LIFT_HALF_LIFE_WEEKS": h}) for name, (p, s, h) in SETTINGS.items()
)
BY_SWAP = {v: k for k, v in SETTINGS.items()}
TOP_KEYS = {"created_at", "manufacturer", "dev_end", "origins", "min_gain", "fixed", "candidates", "chosen"}
FIXED_KEYS = {"lift_kinds", "lift_base", "post_promo", "level_weight", "retailer_level_weight",
              "lift_min_weeks_per_coef", "lift_model", "lift_intercept", "lift_share_step"}
CANDIDATE_KEYS = {"name", "lift_price", "lift_smear", "lift_half_life_weeks", "scored_origins",
                  "aborted_origins", "cells", "regression_cells", "fallback_cells", "price_cells", "overall",
                  "by_promo", "by_source", "by_promo_kind"}
FORECASTS = {"retailer", "manufacturer", "consensus", "naive"}
GROUP_KEYS = {"cells"} | FORECASTS
NULL_GROUP = {"cells": 0, **{f: {"wape": None, "bias": None} for f in FORECASTS}}
# the fake's manufacturer error per candidate: "smear" is far below current.
M_WAPE_FACTOR = {"current": 3.0, "price_kinds": 4.0, "smear": 1.0, "recency": 4.0}

# 70 weeks from 2010-01-06: origins are weeks 17, 30, 43 (dev) and 56 = 2011-01-26 (test).
# The fake run gives UPC 1001 at the 13 weeks after each origin; 1001 is promoted every 6th week, so
# the promotion cells are weeks 18, 24, 30 | 36, 42 | 48, 54 (3, 2 and 2 per dev origin).
SPAN = pd.date_range("2010-01-06", periods=70, freq="7D")
SPAN_DEV = [SPAN[w].date().isoformat() for w in (17, 30, 43)]
SPAN_TEST = SPAN[56].date().isoformat()
PROMO_CELLS = 7
FIRST_ORIGIN_PROMO_CELLS = 3
SECOND_ORIGIN_PROMO_CELLS = 2


def _products() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "upc": [1001, 1002, 2001],
            "description": ["KELL FLAKES", "KELL LOOPS", "GM OS"],
            "manufacturer": ["KELLOGG", "KELLOGG", "GENERAL MI"],
            "category": ["COLD CEREAL"] * 3,
            "sub_category": ["ADULT CEREAL", "KIDS CEREAL", "ALL FAMILY CEREAL"],
            "product_size": ["12 OZ", "10 OZ", "12 OZ"],
        }
    )


def _stores() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "store_id": STORES,
            "store_name": [f"S{s}" for s in STORES],
            "address_state_prov_code": ["OH"] * len(STORES),
            "seg_value_name": ["MAINSTREAM"] * len(STORES),
        }
    )


def _raw(weeks: pd.DatetimeIndex) -> pd.DataFrame:
    """Store x upc x week POS in all 6 stores; 1001 is on feature every 6th week (units x3)."""
    rows = []
    for w, week in enumerate(weeks):
        for store in STORES:
            for upc, base, price in ((1001, 12, 3.0), (1002, 9, 3.5), (2001, 10, 3.2)):
                promo = upc == 1001 and w % 6 == 0
                units = (base + store % 3 + w % 4 + (w % 5 if upc == 1002 else 0)) * (3 if promo else 1)
                shelf = price * 0.8 if promo else price
                rows.append(
                    {
                        "week_end_date": week, "store_num": store, "upc": upc, "units": units,
                        "visits": units, "hhs": units, "spend": round(units * shelf, 2),
                        "price": shelf, "base_price": price, "feature": int(promo), "display": 0, "tpr_only": 0,
                    }
                )
    return pd.DataFrame(rows)


def _build(root, weeks: pd.DatetimeIndex):
    raw = _raw(weeks)
    (root / "raw").mkdir(parents=True)
    raw.to_parquet(root / "raw" / "transactions.parquet")
    owners.build_retailer(_stores(), _products(), raw, root / "retailer" / "retailer.duckdb")
    owners.build_manufacturer(_products(), raw, root / "manufacturer", owners.OUR_MANUFACTURER)
    return root


def _org_files(data_dir) -> set:
    return {p.relative_to(data_dir) for org in ("retailer", "manufacturer") for p in (data_dir / org).rglob("*")}


def _summary(data_dir) -> dict:
    return json.loads((data_dir / "evaluation" / "tune" / "summary.json").read_text())


def _without_time(summary: dict) -> dict:
    return {k: v for k, v in summary.items() if k != "created_at"}



def _others() -> tuple:
    """Every forecast constant tune must leave alone (LIFT_MODEL and LIFT_INTERCEPT included)."""
    return (m_forecast.LIFT_MODEL, m_forecast.LIFT_INTERCEPT, m_forecast.LIFT_KINDS, m_forecast.LIFT_BASE,
            m_forecast.POST_PROMO, m_forecast.LEVEL_WEIGHT, m_forecast.BASELINE_WEEKS,
            m_forecast.LIFT_MIN_WEEKS_PER_COEF, m_forecast.LIFT_SHARE_STEP,
            r_forecast.LEVEL_WEIGHT, r_forecast.BASELINE_WEEKS)


def _swapped() -> tuple:
    return (m_forecast.LIFT_PRICE, m_forecast.LIFT_SMEAR, m_forecast.LIFT_HALF_LIFE_WEEKS)


class FakeRun:
    """Stands in for run_origin: records (as_of, (LIFT_PRICE, LIFT_SMEAR, LIFT_HALF_LIFE_WEEKS), others).

    A completed run returns UPC 1001 at the 13 weeks after as_of (week dates as strings, like the
    consensus record). Both forecasts sit far above the actual, so WAPE grows with the forecast: the
    manufacturer's is 10000 x M_WAPE_FACTOR[candidate name], the retailer's a constant 10000.
    """

    def __init__(self, status="completed", raise_on=None, m_factor=None):
        self.calls = []
        self.status = status
        self.raise_on = raise_on
        self.m_factor = M_WAPE_FACTOR if m_factor is None else m_factor

    def __call__(self, data_dir, as_of):
        as_of = str(as_of)
        swapped = _swapped()
        self.calls.append((as_of, swapped, _others()))
        if self.raise_on is not None and len(self.calls) == self.raise_on:
            raise RuntimeError("boom")
        if self.status != "completed":
            return {"as_of": as_of, "status": "aborted", "reason": "incomplete_forecast", "delivered": None,
                    "cells": []}
        factor = self.m_factor[BY_SWAP[swapped]]
        cells = [
            {"upc": 1001, "week_end_date": (pd.Timestamp(as_of) + pd.Timedelta(days=7 * k)).date().isoformat(),
             "retailer_forecast": 10000.0, "manufacturer_forecast": 10000.0 * factor,
             "consensus": 50.0, "source": "average", "flagged": False}
            for k in range(1, 14)
        ]
        return {"as_of": as_of, "status": "completed", "reason": "ok", "delivered": True, "cells": cells}


class FakeSources:
    """Stands in for lift_sources: records (as_of, swapped constants, upcs, rows of shipments, rows of plan).

    Every row (promotion week or not) of the first dev origin is "regression"; every row of the second
    dev origin is "price" while LIFT_PRICE is "kinds"; every other row is "kinds".
    """

    def __init__(self, raise_on=None):
        self.calls = []
        self.raise_on = raise_on

    def __call__(self, shipments, promo_plan, upcs, effective_as_of):
        self.calls.append((effective_as_of, _swapped(), list(upcs), len(shipments), len(promo_plan)))
        if self.raise_on is not None and len(self.calls) == self.raise_on:
            raise RuntimeError("boom")
        weeks = [pd.Timestamp(effective_as_of) + pd.Timedelta(days=7 * k) for k in range(1, 14)]
        if effective_as_of == date.fromisoformat(SPAN_DEV[0]):
            label = "regression"
        elif effective_as_of == date.fromisoformat(SPAN_DEV[1]) and m_forecast.LIFT_PRICE == "kinds":
            label = "price"
        else:
            label = "kinds"
        rows = [(u, w, label) for u in upcs for w in weeks]
        out = pd.DataFrame(rows, columns=["upc", "week_end_date", "lift_source"])
        return out.astype({"upc": "int64", "week_end_date": "datetime64[ns]"})


def _expected_counts(name: str) -> tuple:
    """(regression_cells, fallback_cells, price_cells) the fakes give a candidate."""
    price = SECOND_ORIGIN_PROMO_CELLS if SETTINGS[name][0] == "kinds" else 0
    return (FIRST_ORIGIN_PROMO_CELLS, PROMO_CELLS - FIRST_ORIGIN_PROMO_CELLS - price, price)


@pytest.fixture(scope="module")
def span_dir(tmp_path_factory):
    return _build(tmp_path_factory.mktemp("span"), SPAN)


@pytest.fixture
def sources(monkeypatch):
    fake = FakeSources()
    monkeypatch.setattr(backtest, "lift_sources", fake)
    return fake


# --- candidates ------------------------------------------------------------


def test_candidates_order_and_min_gain():
    assert tune.CANDIDATES == CANDIDATES
    assert [name for name, _ in tune.CANDIDATES] == ["current", "price_kinds", "smear", "recency"]
    for _, swap in tune.CANDIDATES:
        assert set(swap) == {"LIFT_PRICE", "LIFT_SMEAR", "LIFT_HALF_LIFE_WEEKS"}
    assert tune.MIN_GAIN == 0.01


def test_old_candidates_are_gone():
    for name in ("LIFT_BASES", "POST_PROMOS", "LEVEL_WEIGHTS", "by_method", "_retailer_runs", "_changes"):
        assert not hasattr(tune, name)
    assert ("kinds", None) not in tune.CANDIDATES
    assert all(isinstance(swap, dict) for _, swap in tune.CANDIDATES)


# --- chooser ---------------------------------------------------------------


def _group(m_wape, r_wape=0.0, c_wape=0.0) -> dict:
    return {"retailer": {"wape": r_wape}, "manufacturer": {"wape": m_wape}, "consensus": {"wape": c_wape}}


def _cand(name, promo_m, overall_m=0.0, r_wape=0.0, c_wape=0.0) -> dict:
    price, smear, half_life = SETTINGS[name]
    return {"name": name, "lift_price": price, "lift_smear": smear, "lift_half_life_weeks": half_life,
            "overall": _group(overall_m, r_wape, c_wape),
            "by_promo": {"promo": _group(promo_m, r_wape, c_wape), "non_promo": _group(overall_m)}}


def _cands(current, **others) -> list[dict]:
    """Four candidates: current at `current`, the others at their keyword (promo manufacturer WAPE), else 9.0."""
    return [_cand("current", current), *(_cand(n, others.get(n, 9.0)) for n in NAMES[1:])]


def _pick(name) -> dict:
    price, smear, half_life = SETTINGS[name]
    return {"manufacturer": {"name": name, "lift_price": price, "lift_smear": smear,
                             "lift_half_life_weeks": half_life}}


KEEP = _pick("current")


def test_choose_takes_the_lowest_candidate_at_least_min_gain_below_current():
    assert tune.choose(_cands(0.5, price_kinds=0.45, smear=0.40, recency=0.42)) == _pick("smear")


def test_choose_exactly_one_point_below_is_chosen():
    assert tune.choose(_cands(0.5, smear=0.49)) == _pick("smear")
    # 0.35 - 0.01 is 0.33999999999999997 in floats; the 1e-12 slack still takes 0.34.
    assert 0.35 - 0.01 < 0.34
    assert tune.choose(_cands(0.35, recency=0.34)) == _pick("recency")


def test_choose_less_than_one_point_below_keeps_current():
    assert tune.choose(_cands(0.5, smear=0.4901)) == KEEP
    assert tune.choose(_cands(0.35, recency=0.3401)) == KEEP
    assert tune.choose(_cands(0.5, price_kinds=0.5, smear=0.6)) == KEEP


def test_choose_tie_goes_to_the_earlier_candidate():
    assert tune.choose(_cands(0.5, smear=0.3, recency=0.3)) == _pick("smear")
    assert tune.choose(_cands(0.5, price_kinds=0.3, smear=0.3, recency=0.3)) == _pick("price_kinds")


def test_choose_skips_null():
    assert tune.choose(_cands(0.5, price_kinds=None, smear=0.45)) == _pick("smear")
    assert tune.choose(_cands(0.5, price_kinds=None, smear=None, recency=None)) == KEEP


def test_choose_null_current_is_null():
    assert tune.choose(_cands(None, smear=0.1)) == {"manufacturer": None}
    assert tune.choose([]) == {"manufacturer": None}


def test_choose_ignores_overall_retailer_and_consensus():
    # overall, retailer and consensus all favour price_kinds; the promo manufacturer WAPE favours smear.
    cands = [_cand("current", 0.5, overall_m=0.1, r_wape=9.0, c_wape=9.0),
             _cand("price_kinds", 0.495, overall_m=0.0, r_wape=0.0, c_wape=0.0),
             _cand("smear", 0.45, overall_m=9.0, r_wape=9.0, c_wape=9.0),
             _cand("recency", 0.6, overall_m=0.0, r_wape=0.0, c_wape=0.0)]
    assert tune.choose(cands) == _pick("smear")
    # a large overall gain alone does not move the choice.
    cands = [_cand("current", 0.5, overall_m=0.9), *(_cand(n, 0.5, overall_m=0.0) for n in NAMES[1:])]
    assert tune.choose(cands) == KEEP


# --- lift source counting -------------------------------------------------


def test_lift_counts_only_promotion_cells_by_source(monkeypatch):
    calls = []

    def fake(shipments, promo_plan, upcs, effective_as_of):
        calls.append((effective_as_of, list(upcs)))
        week = pd.Timestamp(effective_as_of) + pd.Timedelta(days=7)
        rows = [(1001, week, "regression"), (1001, week + pd.Timedelta(days=7), "kinds"),
                (1002, week, "price"), (1002, week + pd.Timedelta(days=7), "none")]
        out = pd.DataFrame(rows, columns=["upc", "week_end_date", "lift_source"])
        return out.astype({"upc": "int64", "week_end_date": "datetime64[ns]"})

    monkeypatch.setattr(backtest, "lift_sources", fake)
    cells = pd.DataFrame(
        [("2010-01-06", 1001, "2010-01-13", "feature"), ("2010-01-06", 1001, "2010-01-20", "both"),
         ("2010-01-06", 1002, "2010-01-13", "none"), ("2010-04-07", 1001, "2010-04-14", "price"),
         ("2010-04-07", 1002, "2010-04-14", "price"), ("2010-04-07", 1002, "2010-04-21", "none")],
        columns=["as_of", "upc", "week_end_date", "promo_kind"],
    )
    counts = backtest._lift_counts(cells, pd.DataFrame(), pd.DataFrame(), KELLOGG)
    assert counts == {"regression": 2, "kinds": 1, "price": 1}
    assert calls == [(date(2010, 1, 6), KELLOGG), (date(2010, 4, 7), KELLOGG)]
    assert backtest._lift_counts(cells.iloc[:0], pd.DataFrame(), pd.DataFrame(), KELLOGG) == {
        "regression": 0, "kinds": 0, "price": 0}


# --- command with a fake run_origin ----------------------------------------


def test_runs_only_dev_origins_with_each_candidate(span_dir, monkeypatch, sources):
    fake = FakeRun()
    monkeypatch.setattr(tune, "run_origin", fake)
    before = _org_files(span_dir)
    swapped = _swapped()
    others = _others()

    assert tune.main([str(span_dir)]) == 0

    assert _swapped() == swapped
    assert _others() == others
    assert fake.calls == [(t, SETTINGS[n], others) for n in NAMES for t in SPAN_DEV]
    assert SPAN_TEST not in {c[0] for c in fake.calls}
    assert _org_files(span_dir) == before
    # counting runs per dev origin with promotion cells, inside the candidate's swap, on every
    # shipment and plan row with the Kellogg UPCs.
    ships = pd.read_parquet(span_dir / "manufacturer" / "shipments.parquet")
    plan = pd.read_parquet(span_dir / "manufacturer" / "promo_plan.parquet")
    assert sources.calls == [(date.fromisoformat(t), SETTINGS[n], KELLOGG, len(ships), len(plan))
                             for n in NAMES for t in SPAN_DEV]

    summary = _summary(span_dir)
    assert set(summary) == TOP_KEYS
    assert (summary["manufacturer"], summary["dev_end"], summary["min_gain"]) == ("KELLOGG", "2010-12-31", 0.01)
    assert summary["created_at"].endswith("+00:00")
    assert summary["origins"] == SPAN_DEV
    assert set(summary["fixed"]) == FIXED_KEYS
    assert summary["fixed"] == {
        "lift_kinds": m_forecast.LIFT_KINDS, "lift_base": m_forecast.LIFT_BASE,
        "post_promo": m_forecast.POST_PROMO, "level_weight": m_forecast.LEVEL_WEIGHT,
        "retailer_level_weight": r_forecast.LEVEL_WEIGHT,
        "lift_min_weeks_per_coef": m_forecast.LIFT_MIN_WEEKS_PER_COEF,
        "lift_model": m_forecast.LIFT_MODEL, "lift_intercept": m_forecast.LIFT_INTERCEPT,
        "lift_share_step": m_forecast.LIFT_SHARE_STEP,
    }
    assert [(c["name"], (c["lift_price"], c["lift_smear"], c["lift_half_life_weeks"]))
            for c in summary["candidates"]] == list(SETTINGS.items())
    for c in summary["candidates"]:
        assert set(c) == CANDIDATE_KEYS
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (3, 0, 39)
        assert set(c["overall"]) == GROUP_KEYS
        assert set(c["by_promo"]) == {"promo", "non_promo"}
        assert c["by_promo"]["promo"]["cells"] == PROMO_CELLS
        assert c["by_promo"]["promo"]["manufacturer"]["wape"] is not None
        assert set(c["by_source"]) == {"average", "manufacturer", "retailer"}
        assert all(set(g) == GROUP_KEYS for g in c["by_source"].values())
        assert set(c["by_promo_kind"]) == set(PROMO_KINDS)
        promo = sum(v["overall"]["cells"] for k, v in c["by_promo_kind"].items() if k != "none")
        assert promo == PROMO_CELLS
        assert (c["regression_cells"], c["fallback_cells"], c["price_cells"]) == _expected_counts(c["name"])
    assert summary["chosen"] == _pick("smear")


def test_fixed_is_read_from_the_modules_at_run_time(span_dir, monkeypatch, sources):
    monkeypatch.setattr(tune, "run_origin", FakeRun())
    monkeypatch.setattr(m_forecast, "LIFT_KINDS", "four")
    monkeypatch.setattr(m_forecast, "LIFT_BASE", "current")
    monkeypatch.setattr(m_forecast, "POST_PROMO", True)
    monkeypatch.setattr(m_forecast, "LEVEL_WEIGHT", 0.75)
    monkeypatch.setattr(m_forecast, "LIFT_MIN_WEEKS_PER_COEF", 5)
    monkeypatch.setattr(m_forecast, "LIFT_MODEL", "display")
    monkeypatch.setattr(m_forecast, "LIFT_INTERCEPT", "per_upc")
    monkeypatch.setattr(m_forecast, "LIFT_SHARE_STEP", 0.1)
    monkeypatch.setattr(r_forecast, "LEVEL_WEIGHT", 1.0)
    fake_others = _others()
    assert tune.main([str(span_dir)]) == 0
    assert _summary(span_dir)["fixed"] == {"lift_kinds": "four", "lift_base": "current", "post_promo": True,
                                           "level_weight": 0.75, "retailer_level_weight": 1.0,
                                           "lift_min_weeks_per_coef": 5, "lift_model": "display",
                                           "lift_intercept": "per_upc", "lift_share_step": 0.1}
    assert _others() == fake_others


def test_tie_in_the_command_keeps_the_earlier_candidate(span_dir, monkeypatch, sources):
    factor = {**dict.fromkeys(NAMES, 2.0), "current": 3.0}
    monkeypatch.setattr(tune, "run_origin", FakeRun(m_factor=factor))
    assert tune.main([str(span_dir)]) == 0
    assert _summary(span_dir)["chosen"] == _pick("price_kinds")


def test_no_candidate_better_keeps_current_and_exits_0(span_dir, monkeypatch, sources):
    monkeypatch.setattr(tune, "run_origin", FakeRun(m_factor=dict.fromkeys(NAMES, 2.0)))
    assert tune.main([str(span_dir)]) == 0
    assert _summary(span_dir)["chosen"] == KEEP


def test_constants_restored_when_a_run_raises(span_dir, monkeypatch, sources):
    fake = FakeRun(raise_on=len(SPAN_DEV) + 1)  # first origin of the second candidate
    monkeypatch.setattr(tune, "run_origin", fake)
    swapped = _swapped()
    others = _others()
    with pytest.raises(RuntimeError):
        tune.main([str(span_dir)])
    assert fake.calls[-1] == (SPAN_DEV[0], SETTINGS["price_kinds"], others)
    assert _swapped() == swapped
    assert _others() == others


def test_constants_restored_when_counting_raises(span_dir, monkeypatch):
    fake = FakeSources(raise_on=len(SPAN_DEV) + 1)  # first origin of the second candidate
    monkeypatch.setattr(backtest, "lift_sources", fake)
    monkeypatch.setattr(tune, "run_origin", FakeRun())
    swapped = _swapped()
    others = _others()
    with pytest.raises(RuntimeError):
        tune.main([str(span_dir)])
    assert fake.calls[-1][1] == SETTINGS["price_kinds"]
    assert _swapped() == swapped
    assert _others() == others


def test_every_origin_aborted_exits_1(span_dir, monkeypatch, sources):
    monkeypatch.setattr(tune, "run_origin", FakeRun(status="aborted"))
    assert tune.main([str(span_dir)]) == 1
    summary = _summary(span_dir)
    assert summary["chosen"] == {"manufacturer": None}
    assert sources.calls == []
    for c in summary["candidates"]:
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (0, 3, 0)
        assert (c["regression_cells"], c["fallback_cells"], c["price_cells"]) == (0, 0, 0)
        assert c["overall"] == NULL_GROUP
        assert c["by_promo"]["promo"] == NULL_GROUP


def test_same_content_twice_and_stdout_is_the_summary(span_dir, monkeypatch, capsys, sources):
    monkeypatch.setattr(tune, "run_origin", FakeRun())
    tune.main([str(span_dir)])
    first = json.loads(capsys.readouterr().out)
    assert first == _summary(span_dir)
    tune.main([str(span_dir)])
    assert _without_time(first) == _without_time(_summary(span_dir))


def test_no_dev_origin_exits_1(tmp_path, monkeypatch, sources):
    # 40 weeks from 2011-01-05: both origins are after DEV_END.
    data_dir = _build(tmp_path, pd.date_range("2011-01-05", periods=40, freq="7D"))
    fake = FakeRun()
    monkeypatch.setattr(tune, "run_origin", fake)
    assert tune.main([str(data_dir)]) == 1
    assert fake.calls == []
    summary = _summary(data_dir)
    assert summary["origins"] == []
    assert summary["chosen"] == {"manufacturer": None}
    assert len(summary["candidates"]) == 4
    for c in summary["candidates"]:
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (0, 0, 0)
        assert (c["regression_cells"], c["fallback_cells"], c["price_cells"]) == (0, 0, 0)
        assert c["overall"] == NULL_GROUP


def test_missing_input_exits_2(tmp_path, capsys):
    data_dir = _build(tmp_path, SPAN[:40])
    (data_dir / "manufacturer" / "promo_plan.parquet").unlink()
    assert tune.main([str(data_dir)]) == 2
    assert "promo_plan.parquet" in capsys.readouterr().err
    assert not (data_dir / "evaluation").exists()


# --- command end to end with the real run_origin ---------------------------


def test_end_to_end_on_dev_origins(tmp_path):
    # 40 weeks from 2009-01-07: origins 2009-04-08 and 2009-07-08, both dev.
    data_dir = _build(tmp_path, pd.date_range("2009-01-07", periods=40, freq="7D"))
    assert all(date.fromisoformat(t) <= DEV_END for t in ["2009-04-08", "2009-07-08"])
    before = _org_files(data_dir)
    swapped = _swapped()
    others = _others()

    assert tune.main([str(data_dir)]) == 0
    summary = _summary(data_dir)
    assert summary["origins"] == ["2009-04-08", "2009-07-08"]
    assert [c["name"] for c in summary["candidates"]] == list(NAMES)
    for c in summary["candidates"]:
        assert set(c) == CANDIDATE_KEYS
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (2, 0, 2 * 2 * 13)
        assert all(c["overall"][f]["wape"] is not None for f in FORECASTS)
        promo = sum(v["overall"]["cells"] for k, v in c["by_promo_kind"].items() if k != "none")
        assert promo > 0
        assert c["by_promo"]["promo"]["cells"] == promo
        # display is 0 in every week, so no fit has full rank, and every promotion week is a feature
        # week (not price): every promotion cell takes the kinds lift.
        assert (c["regression_cells"], c["fallback_cells"], c["price_cells"]) == (0, promo, 0)
    chosen = summary["chosen"]["manufacturer"]
    assert chosen["name"] in NAMES
    assert (chosen["lift_price"], chosen["lift_smear"], chosen["lift_half_life_weeks"]) == SETTINGS[chosen["name"]]
    assert _swapped() == swapped
    assert _others() == others
    assert _org_files(data_dir) == before
