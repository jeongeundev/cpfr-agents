"""The continuous-lift tuning command on synthetic data (no key, no real data, no port).

Most tests replace `run_origin` with a fake that records the origins it is called with and the
forecast constants the organization modules hold during each call (manufacturer LIFT_MODEL,
LIFT_INTERCEPT and every other constant tune must leave alone), and `lift_sources` with a fake that
records the constants it sees and labels every row of an origin "regression" or "kinds". One test
runs the real `run_origin` and `lift_sources` end to end on a 2009 raw file whose two origins are
both in the dev period.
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
KINDS = ("kinds", None)
CANDIDATES = (
    KINDS,
    ("display", "pooled"),
    ("display_feature", "pooled"),
    ("display_feature_discount", "pooled"),
    ("display", "per_upc"),
    ("display_feature", "per_upc"),
    ("display_feature_discount", "per_upc"),
)
FORMULAS = CANDIDATES[1:]
TOP_KEYS = {"created_at", "manufacturer", "dev_end", "origins", "min_gain", "fixed", "candidates", "chosen"}
FIXED_KEYS = {"lift_kinds", "lift_base", "post_promo", "level_weight", "retailer_level_weight",
              "lift_min_weeks_per_coef"}
CANDIDATE_KEYS = {"lift_model", "lift_intercept", "scored_origins", "aborted_origins", "cells",
                  "regression_cells", "fallback_cells", "overall", "by_source", "by_promo_kind"}
FORECASTS = {"retailer", "manufacturer", "consensus", "naive"}
GROUP_KEYS = {"cells"} | FORECASTS
NULL_GROUP = {"cells": 0, **{f: {"wape": None, "bias": None} for f in FORECASTS}}
# the fake's manufacturer error per candidate: ("display_feature", "pooled") is far below kinds.
M_WAPE_FACTOR = {**dict.fromkeys(CANDIDATES, 4.0), KINDS: 3.0, ("display_feature", "pooled"): 1.0}

# 70 weeks from 2010-01-06: origins are weeks 17, 30, 43 (dev) and 56 = 2011-01-26 (test).
# The fake run gives UPC 1001 at the 13 weeks after each origin; 1001 is promoted every 6th week, so
# the promotion cells are weeks 18, 24, 30 | 36, 42 | 48, 54 (3, 2 and 2 per dev origin).
SPAN = pd.date_range("2010-01-06", periods=70, freq="7D")
SPAN_DEV = [SPAN[w].date().isoformat() for w in (17, 30, 43)]
SPAN_TEST = SPAN[56].date().isoformat()
PROMO_CELLS = 7
FIRST_ORIGIN_PROMO_CELLS = 3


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
    """Every forecast constant tune must leave alone."""
    return (m_forecast.LIFT_KINDS, m_forecast.LIFT_BASE, m_forecast.POST_PROMO, m_forecast.LEVEL_WEIGHT,
            m_forecast.BASELINE_WEEKS, m_forecast.LIFT_MIN_WEEKS_PER_COEF, m_forecast.LIFT_SHARE_STEP,
            r_forecast.LEVEL_WEIGHT, r_forecast.BASELINE_WEEKS)


def _swapped() -> tuple:
    return (m_forecast.LIFT_MODEL, m_forecast.LIFT_INTERCEPT)


def _expected(candidate, intercept) -> tuple:
    """(LIFT_MODEL, LIFT_INTERCEPT) during a candidate's run; kinds keeps the module's intercept."""
    model, cand_intercept = candidate
    return (model, intercept if cand_intercept is None else cand_intercept)


class FakeRun:
    """Stands in for run_origin: records (as_of, (LIFT_MODEL, LIFT_INTERCEPT), other constants) per call.

    A completed run returns UPC 1001 at the 13 weeks after as_of (week dates as strings, like the
    consensus record). Both forecasts sit far above the actual, so WAPE grows with the forecast: the
    manufacturer's is 10000 x M_WAPE_FACTOR[candidate], the retailer's a constant 10000.
    """

    def __init__(self, status="completed", raise_on=None, m_factor=None):
        self.calls = []
        self.status = status
        self.raise_on = raise_on
        self.m_factor = M_WAPE_FACTOR if m_factor is None else m_factor

    def __call__(self, data_dir, as_of):
        as_of = str(as_of)
        model, intercept = _swapped()
        self.calls.append((as_of, (model, intercept), _others()))
        if self.raise_on is not None and len(self.calls) == self.raise_on:
            raise RuntimeError("boom")
        if self.status != "completed":
            return {"as_of": as_of, "status": "aborted", "reason": "incomplete_forecast", "delivered": None,
                    "cells": []}
        factor = self.m_factor[KINDS if model == "kinds" else (model, intercept)]
        cells = [
            {"upc": 1001, "week_end_date": (pd.Timestamp(as_of) + pd.Timedelta(days=7 * k)).date().isoformat(),
             "retailer_forecast": 10000.0, "manufacturer_forecast": 10000.0 * factor,
             "consensus": 50.0, "source": "average", "flagged": False}
            for k in range(1, 14)
        ]
        return {"as_of": as_of, "status": "completed", "reason": "ok", "delivered": True, "cells": cells}


class FakeSources:
    """Stands in for lift_sources: records (as_of, (LIFT_MODEL, LIFT_INTERCEPT), upcs, rows of shipments).

    Every row (promotion week or not) of the first dev origin is "regression" under a formula model,
    every other row "kinds", so only the first origin's 3 promotion cells count as regression.
    """

    def __init__(self, raise_on=None):
        self.calls = []
        self.raise_on = raise_on

    def __call__(self, shipments, promo_plan, upcs, effective_as_of):
        self.calls.append((effective_as_of, _swapped(), list(upcs), len(shipments), len(promo_plan)))
        if self.raise_on is not None and len(self.calls) == self.raise_on:
            raise RuntimeError("boom")
        weeks = [pd.Timestamp(effective_as_of) + pd.Timedelta(days=7 * k) for k in range(1, 14)]
        regression = m_forecast.LIFT_MODEL != "kinds" and effective_as_of == date.fromisoformat(SPAN_DEV[0])
        rows = [(u, w, "regression" if regression else "kinds") for u in upcs for w in weeks]
        out = pd.DataFrame(rows, columns=["upc", "week_end_date", "lift_source"])
        return out.astype({"upc": "int64", "week_end_date": "datetime64[ns]"})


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
    assert len(tune.CANDIDATES) == 7
    assert tune.MIN_GAIN == 0.01


def test_old_candidates_are_gone():
    for name in ("LIFT_BASES", "POST_PROMOS", "LEVEL_WEIGHTS", "by_method", "_retailer_runs", "_changes"):
        assert not hasattr(tune, name)
    assert "two" not in tune.CANDIDATES and "four" not in tune.CANDIDATES


# --- chooser ---------------------------------------------------------------


def _cand(candidate, m_wape, r_wape=0.0, c_wape=0.0) -> dict:
    model, intercept = candidate
    return {"lift_model": model, "lift_intercept": intercept,
            "overall": {"retailer": {"wape": r_wape}, "manufacturer": {"wape": m_wape},
                        "consensus": {"wape": c_wape}}}


def _cands(kinds_wape, **formula_wapes) -> list[dict]:
    """Seven candidates: kinds at `kinds_wape`, formula i (1-based, as f1..f6) at its keyword, else 9.0."""
    wapes = [formula_wapes.get(f"f{i}", 9.0) for i in range(1, 7)]
    return [_cand(KINDS, kinds_wape), *(_cand(c, w) for c, w in zip(FORMULAS, wapes))]


def _pick(candidate) -> dict:
    return {"manufacturer": {"lift_model": candidate[0], "lift_intercept": candidate[1]}}


KEEP = {"manufacturer": {"lift_model": "kinds", "lift_intercept": None}}


def test_choose_takes_the_lowest_formula_at_least_min_gain_below_kinds():
    assert tune.choose(_cands(0.5, f1=0.45, f3=0.40, f5=0.42)) == _pick(FORMULAS[2])


def test_choose_exactly_one_point_below_is_chosen():
    assert tune.choose(_cands(0.5, f2=0.49)) == _pick(FORMULAS[1])
    # 0.35 - 0.01 is 0.33999999999999997 in floats; the 1e-12 slack still takes 0.34.
    assert 0.35 - 0.01 < 0.34
    assert tune.choose(_cands(0.35, f4=0.34)) == _pick(FORMULAS[3])


def test_choose_less_than_one_point_below_keeps_kinds():
    assert tune.choose(_cands(0.5, f2=0.4901)) == KEEP
    assert tune.choose(_cands(0.35, f4=0.3401)) == KEEP
    assert tune.choose(_cands(0.5, f1=0.5, f6=0.6)) == KEEP


def test_choose_tie_among_formulas_goes_to_the_earlier_candidate():
    assert tune.choose(_cands(0.5, f2=0.3, f5=0.3)) == _pick(FORMULAS[1])
    assert tune.choose(_cands(0.5, **{f"f{i}": 0.3 for i in range(1, 7)})) == _pick(FORMULAS[0])


def test_choose_skips_null_and_ignores_retailer_and_consensus():
    cands = [_cand(KINDS, 0.5, r_wape=9.0, c_wape=9.0), _cand(FORMULAS[0], None, r_wape=0.0, c_wape=0.0),
             *(_cand(c, 0.45, r_wape=9.0, c_wape=9.0) for c in FORMULAS[1:])]
    assert tune.choose(cands) == _pick(FORMULAS[1])
    assert tune.choose(_cands(0.5, **{f"f{i}": None for i in range(1, 7)})) == KEEP


def test_choose_null_kinds_is_null():
    assert tune.choose(_cands(None, f1=0.1)) == {"manufacturer": None}
    assert tune.choose([]) == {"manufacturer": None}


# --- lift source counting -------------------------------------------------


def test_lift_counts_only_promotion_cells_by_source(monkeypatch):
    calls = []

    def fake(shipments, promo_plan, upcs, effective_as_of):
        calls.append((effective_as_of, list(upcs)))
        week = pd.Timestamp(effective_as_of) + pd.Timedelta(days=7)
        rows = [(1001, week, "regression"), (1001, week + pd.Timedelta(days=7), "kinds"),
                (1002, week, "kinds"), (1002, week + pd.Timedelta(days=7), "none")]
        out = pd.DataFrame(rows, columns=["upc", "week_end_date", "lift_source"])
        return out.astype({"upc": "int64", "week_end_date": "datetime64[ns]"})

    monkeypatch.setattr(backtest, "lift_sources", fake)
    cells = pd.DataFrame(
        [("2010-01-06", 1001, "2010-01-13", "feature"), ("2010-01-06", 1001, "2010-01-20", "both"),
         ("2010-01-06", 1002, "2010-01-13", "none"), ("2010-04-07", 1001, "2010-04-14", "price"),
         ("2010-04-07", 1002, "2010-04-14", "display"), ("2010-04-07", 1002, "2010-04-21", "none")],
        columns=["as_of", "upc", "week_end_date", "promo_kind"],
    )
    counts = backtest._lift_counts(cells, pd.DataFrame(), pd.DataFrame(), KELLOGG)
    assert counts == {"regression": 2, "kinds": 2}
    assert calls == [(date(2010, 1, 6), KELLOGG), (date(2010, 4, 7), KELLOGG)]
    assert backtest._lift_counts(cells.iloc[:0], pd.DataFrame(), pd.DataFrame(), KELLOGG) == {
        "regression": 0, "kinds": 0}


# --- command with a fake run_origin ----------------------------------------


def test_runs_only_dev_origins_with_each_candidate(span_dir, monkeypatch, sources):
    fake = FakeRun()
    monkeypatch.setattr(tune, "run_origin", fake)
    before = _org_files(span_dir)
    swapped = _swapped()
    intercept = m_forecast.LIFT_INTERCEPT
    others = _others()

    assert tune.main([str(span_dir)]) == 0

    assert _swapped() == swapped
    assert _others() == others
    assert fake.calls == [(t, _expected(c, intercept), others) for c in CANDIDATES for t in SPAN_DEV]
    assert SPAN_TEST not in {c[0] for c in fake.calls}
    assert _org_files(span_dir) == before
    # counting runs per dev origin with promotion cells, inside the candidate's swap, on every
    # shipment and plan row with the Kellogg UPCs.
    ships = pd.read_parquet(span_dir / "manufacturer" / "shipments.parquet")
    plan = pd.read_parquet(span_dir / "manufacturer" / "promo_plan.parquet")
    assert sources.calls == [(date.fromisoformat(t), _expected(c, intercept), KELLOGG, len(ships), len(plan))
                             for c in CANDIDATES for t in SPAN_DEV]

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
    }
    assert [(c["lift_model"], c["lift_intercept"]) for c in summary["candidates"]] == list(CANDIDATES)
    for c in summary["candidates"]:
        assert set(c) == CANDIDATE_KEYS
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (3, 0, 39)
        assert set(c["overall"]) == GROUP_KEYS
        assert set(c["by_source"]) == {"average", "manufacturer", "retailer"}
        assert all(set(g) == GROUP_KEYS for g in c["by_source"].values())
        assert set(c["by_promo_kind"]) == set(PROMO_KINDS)
        promo = sum(v["overall"]["cells"] for k, v in c["by_promo_kind"].items() if k != "none")
        assert promo == PROMO_CELLS
        regression = 0 if c["lift_model"] == "kinds" else FIRST_ORIGIN_PROMO_CELLS
        assert (c["regression_cells"], c["fallback_cells"]) == (regression, PROMO_CELLS - regression)
    assert summary["chosen"] == _pick(("display_feature", "pooled"))


def test_kinds_keeps_the_module_intercept(span_dir, monkeypatch, sources):
    fake = FakeRun()
    monkeypatch.setattr(tune, "run_origin", fake)
    monkeypatch.setattr(m_forecast, "LIFT_INTERCEPT", "per_upc")
    assert tune.main([str(span_dir)]) == 0
    assert {c[1] for c in fake.calls[: len(SPAN_DEV)]} == {("kinds", "per_upc")}
    assert m_forecast.LIFT_INTERCEPT == "per_upc"


def test_fixed_is_read_from_the_modules_at_run_time(span_dir, monkeypatch, sources):
    monkeypatch.setattr(tune, "run_origin", FakeRun())
    monkeypatch.setattr(m_forecast, "LIFT_KINDS", "four")
    monkeypatch.setattr(m_forecast, "LIFT_BASE", "current")
    monkeypatch.setattr(m_forecast, "POST_PROMO", True)
    monkeypatch.setattr(m_forecast, "LEVEL_WEIGHT", 0.75)
    monkeypatch.setattr(m_forecast, "LIFT_MIN_WEEKS_PER_COEF", 5)
    monkeypatch.setattr(r_forecast, "LEVEL_WEIGHT", 1.0)
    assert tune.main([str(span_dir)]) == 0
    assert _summary(span_dir)["fixed"] == {"lift_kinds": "four", "lift_base": "current", "post_promo": True,
                                           "level_weight": 0.75, "retailer_level_weight": 1.0,
                                           "lift_min_weeks_per_coef": 5}


def test_tie_in_the_command_keeps_the_earlier_formula(span_dir, monkeypatch, sources):
    factor = {**dict.fromkeys(CANDIDATES, 2.0), KINDS: 3.0}
    monkeypatch.setattr(tune, "run_origin", FakeRun(m_factor=factor))
    assert tune.main([str(span_dir)]) == 0
    assert _summary(span_dir)["chosen"] == _pick(FORMULAS[0])


def test_no_formula_better_keeps_kinds_and_exits_0(span_dir, monkeypatch, sources):
    monkeypatch.setattr(tune, "run_origin", FakeRun(m_factor=dict.fromkeys(CANDIDATES, 2.0)))
    assert tune.main([str(span_dir)]) == 0
    assert _summary(span_dir)["chosen"] == KEEP


def test_constants_restored_when_a_run_raises(span_dir, monkeypatch, sources):
    fake = FakeRun(raise_on=len(SPAN_DEV) + 1)  # first origin of the second candidate
    monkeypatch.setattr(tune, "run_origin", fake)
    swapped = _swapped()
    others = _others()
    with pytest.raises(RuntimeError):
        tune.main([str(span_dir)])
    assert fake.calls[-1] == (SPAN_DEV[0], CANDIDATES[1], others)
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
    assert fake.calls[-1][1] == CANDIDATES[1]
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
        assert (c["regression_cells"], c["fallback_cells"]) == (0, 0)
        assert c["overall"] == NULL_GROUP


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
    assert len(summary["candidates"]) == 7
    for c in summary["candidates"]:
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (0, 0, 0)
        assert (c["regression_cells"], c["fallback_cells"]) == (0, 0)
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
    assert [(c["lift_model"], c["lift_intercept"]) for c in summary["candidates"]] == list(CANDIDATES)
    for c in summary["candidates"]:
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (2, 0, 2 * 2 * 13)
        assert all(c["overall"][f]["wape"] is not None for f in FORECASTS)
        promo = sum(v["overall"]["cells"] for k, v in c["by_promo_kind"].items() if k != "none")
        assert promo > 0
        # display is 0 in every week, so no fit has full rank: every promotion cell falls back.
        assert (c["regression_cells"], c["fallback_cells"]) == (0, promo)
    chosen = summary["chosen"]["manufacturer"]
    assert (chosen["lift_model"], chosen["lift_intercept"]) in tune.CANDIDATES
    assert _swapped() == swapped
    assert _others() == others
    assert _org_files(data_dir) == before
