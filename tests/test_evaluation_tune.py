"""The lift-kind tuning command on synthetic data (no key, no real data, no port).

Most tests replace `run_origin` with a fake that records the origins it is called with and the
forecast constants (manufacturer LIFT_KINDS, LIFT_BASE, POST_PROMO, LEVEL_WEIGHT, BASELINE_WEEKS;
retailer LEVEL_WEIGHT, BASELINE_WEEKS) the organization modules hold during each call. One test
runs the real `run_origin` end to end on a 2009 raw file whose two origins are both in the dev period.
"""

import json
from datetime import date

import pandas as pd
import pytest

import cpfr.manufacturer.forecast as m_forecast
import cpfr.retailer.forecast as r_forecast
from cpfr.data import owners
from cpfr.evaluation import tune
from cpfr.evaluation.metrics import DEV_END, PROMO_KINDS

STORES = [101, 102, 103, 104, 105, 106]
KINDS = ("two", "four", "four_pooled")
TOP_KEYS = {"created_at", "manufacturer", "dev_end", "origins", "fixed", "candidates", "chosen"}
FIXED_KEYS = {"lift_base", "post_promo", "level_weight", "retailer_level_weight"}
CANDIDATE_KEYS = {"lift_kinds", "scored_origins", "aborted_origins", "cells", "overall", "by_source",
                  "by_promo_kind"}
FORECASTS = {"retailer", "manufacturer", "consensus", "naive"}
GROUP_KEYS = {"cells"} | FORECASTS
NULL_GROUP = {"cells": 0, **{f: {"wape": None, "bias": None} for f in FORECASTS}}
M_WAPE_FACTOR = {"two": 3.0, "four": 1.0, "four_pooled": 2.0}  # the fake's manufacturer error per kind

# 70 weeks from 2010-01-06: origins are weeks 17, 30, 43 (dev) and 56 = 2011-01-26 (test).
SPAN = pd.date_range("2010-01-06", periods=70, freq="7D")
SPAN_DEV = [SPAN[w].date().isoformat() for w in (17, 30, 43)]
SPAN_TEST = SPAN[56].date().isoformat()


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
    return (m_forecast.LIFT_BASE, m_forecast.POST_PROMO, m_forecast.LEVEL_WEIGHT, m_forecast.BASELINE_WEEKS,
            r_forecast.LEVEL_WEIGHT, r_forecast.BASELINE_WEEKS)


class FakeRun:
    """Stands in for run_origin: records (as_of, LIFT_KINDS, other constants) per call.

    A completed run returns one cell for UPC 1001 the week after as_of. Both forecasts sit far above
    the actual, so WAPE grows with the forecast: the manufacturer's is 10000 x M_WAPE_FACTOR[kinds],
    the retailer's a constant 10000.
    """

    def __init__(self, status="completed", raise_on=None, m_factor=None):
        self.calls = []
        self.status = status
        self.raise_on = raise_on
        self.m_factor = M_WAPE_FACTOR if m_factor is None else m_factor

    def __call__(self, data_dir, as_of):
        as_of = str(as_of)
        kinds = m_forecast.LIFT_KINDS
        self.calls.append((as_of, kinds, _others()))
        if self.raise_on is not None and len(self.calls) == self.raise_on:
            raise RuntimeError("boom")
        if self.status != "completed":
            return {"as_of": as_of, "status": "aborted", "reason": "incomplete_forecast", "delivered": None,
                    "cells": []}
        week = (pd.Timestamp(as_of) + pd.Timedelta(days=7)).date().isoformat()
        cell = {"upc": 1001, "week_end_date": week, "retailer_forecast": 10000.0,
                "manufacturer_forecast": 10000.0 * self.m_factor[kinds],
                "consensus": 50.0, "source": "average", "flagged": False}
        return {"as_of": as_of, "status": "completed", "reason": "ok", "delivered": True, "cells": [cell]}


@pytest.fixture(scope="module")
def span_dir(tmp_path_factory):
    return _build(tmp_path_factory.mktemp("span"), SPAN)


# --- candidates ------------------------------------------------------------


def test_candidates_order():
    assert tune.CANDIDATES == KINDS


def test_old_grid_is_gone():
    for name in ("LIFT_BASES", "POST_PROMOS", "LEVEL_WEIGHTS", "by_method", "_retailer_runs", "_changes"):
        assert not hasattr(tune, name)


# --- chooser ---------------------------------------------------------------


def _cand(kinds, m_wape, r_wape=0.0, c_wape=0.0) -> dict:
    return {"lift_kinds": kinds, "overall": {"retailer": {"wape": r_wape}, "manufacturer": {"wape": m_wape},
                                             "consensus": {"wape": c_wape}}}


def test_choose_takes_lowest_manufacturer_wape():
    cands = [_cand("two", 0.3), _cand("four", 0.4), _cand("four_pooled", 0.2)]
    assert tune.choose(cands) == {"manufacturer": {"lift_kinds": "four_pooled"}}


def test_choose_tie_goes_to_the_earlier_candidate():
    assert tune.choose([_cand(k, 0.3) for k in KINDS]) == {"manufacturer": {"lift_kinds": "two"}}
    cands = [_cand("two", 0.5), _cand("four", 0.2), _cand("four_pooled", 0.2)]
    assert tune.choose(cands) == {"manufacturer": {"lift_kinds": "four"}}


def test_choose_skips_null_and_ignores_retailer_and_consensus():
    cands = [_cand("two", None, r_wape=0.0, c_wape=0.0), _cand("four", 0.5, r_wape=9.0, c_wape=9.0),
             _cand("four_pooled", 0.4, r_wape=9.0, c_wape=9.0)]
    assert tune.choose(cands) == {"manufacturer": {"lift_kinds": "four_pooled"}}


def test_choose_all_null_is_null():
    assert tune.choose([_cand(k, None) for k in KINDS]) == {"manufacturer": None}
    assert tune.choose([]) == {"manufacturer": None}


# --- command with a fake run_origin ----------------------------------------


def test_runs_only_dev_origins_with_each_candidate(span_dir, monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(tune, "run_origin", fake)
    before = _org_files(span_dir)
    kinds = m_forecast.LIFT_KINDS
    others = _others()

    assert tune.main([str(span_dir)]) == 0

    assert m_forecast.LIFT_KINDS == kinds
    assert _others() == others
    assert fake.calls == [(t, k, others) for k in KINDS for t in SPAN_DEV]
    assert SPAN_TEST not in {c[0] for c in fake.calls}
    assert _org_files(span_dir) == before

    summary = _summary(span_dir)
    assert set(summary) == TOP_KEYS
    assert (summary["manufacturer"], summary["dev_end"]) == ("KELLOGG", "2010-12-31")
    assert summary["created_at"].endswith("+00:00")
    assert summary["origins"] == SPAN_DEV
    assert summary["fixed"] == {"lift_base": m_forecast.LIFT_BASE, "post_promo": m_forecast.POST_PROMO,
                                "level_weight": m_forecast.LEVEL_WEIGHT,
                                "retailer_level_weight": r_forecast.LEVEL_WEIGHT}
    assert [c["lift_kinds"] for c in summary["candidates"]] == list(KINDS)
    for c in summary["candidates"]:
        assert set(c) == CANDIDATE_KEYS
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (3, 0, 3)
        assert set(c["overall"]) == GROUP_KEYS
        assert set(c["by_source"]) == {"average", "manufacturer", "retailer"}
        assert all(set(g) == GROUP_KEYS for g in c["by_source"].values())
        assert set(c["by_promo_kind"]) == set(PROMO_KINDS)
    assert summary["chosen"] == {"manufacturer": {"lift_kinds": "four"}}


def test_fixed_is_read_from_the_modules_at_run_time(span_dir, monkeypatch):
    monkeypatch.setattr(tune, "run_origin", FakeRun())
    monkeypatch.setattr(m_forecast, "LIFT_BASE", "current")
    monkeypatch.setattr(m_forecast, "POST_PROMO", True)
    monkeypatch.setattr(m_forecast, "LEVEL_WEIGHT", 0.75)
    monkeypatch.setattr(r_forecast, "LEVEL_WEIGHT", 1.0)
    assert tune.main([str(span_dir)]) == 0
    assert _summary(span_dir)["fixed"] == {"lift_base": "current", "post_promo": True, "level_weight": 0.75,
                                           "retailer_level_weight": 1.0}


def test_tie_in_the_command_keeps_the_first_candidate(span_dir, monkeypatch):
    monkeypatch.setattr(tune, "run_origin", FakeRun(m_factor=dict.fromkeys(KINDS, 2.0)))
    assert tune.main([str(span_dir)]) == 0
    assert _summary(span_dir)["chosen"] == {"manufacturer": {"lift_kinds": "two"}}


def test_constants_restored_when_a_run_raises(span_dir, monkeypatch):
    fake = FakeRun(raise_on=len(SPAN_DEV) + 1)  # first origin of the second candidate
    monkeypatch.setattr(tune, "run_origin", fake)
    kinds = m_forecast.LIFT_KINDS
    others = _others()
    with pytest.raises(RuntimeError):
        tune.main([str(span_dir)])
    assert fake.calls[-1] == (SPAN_DEV[0], "four", others)
    assert m_forecast.LIFT_KINDS == kinds
    assert _others() == others


def test_every_origin_aborted_exits_1(span_dir, monkeypatch):
    monkeypatch.setattr(tune, "run_origin", FakeRun(status="aborted"))
    assert tune.main([str(span_dir)]) == 1
    summary = _summary(span_dir)
    assert summary["chosen"] == {"manufacturer": None}
    for c in summary["candidates"]:
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (0, 3, 0)
        assert c["overall"] == NULL_GROUP


def test_same_content_twice_and_stdout_is_the_summary(span_dir, monkeypatch, capsys):
    monkeypatch.setattr(tune, "run_origin", FakeRun())
    tune.main([str(span_dir)])
    first = json.loads(capsys.readouterr().out)
    assert first == _summary(span_dir)
    tune.main([str(span_dir)])
    assert _without_time(first) == _without_time(_summary(span_dir))


def test_no_dev_origin_exits_1(tmp_path, monkeypatch):
    # 40 weeks from 2011-01-05: both origins are after DEV_END.
    data_dir = _build(tmp_path, pd.date_range("2011-01-05", periods=40, freq="7D"))
    fake = FakeRun()
    monkeypatch.setattr(tune, "run_origin", fake)
    assert tune.main([str(data_dir)]) == 1
    assert fake.calls == []
    summary = _summary(data_dir)
    assert summary["origins"] == []
    assert summary["chosen"] == {"manufacturer": None}
    for c in summary["candidates"]:
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (0, 0, 0)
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
    kinds = m_forecast.LIFT_KINDS
    others = _others()

    assert tune.main([str(data_dir)]) == 0
    summary = _summary(data_dir)
    assert summary["origins"] == ["2009-04-08", "2009-07-08"]
    assert [c["lift_kinds"] for c in summary["candidates"]] == list(KINDS)
    for c in summary["candidates"]:
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (2, 0, 2 * 2 * 13)
        assert all(c["overall"][f]["wape"] is not None for f in FORECASTS)
    assert summary["chosen"]["manufacturer"]["lift_kinds"] in tune.CANDIDATES
    assert m_forecast.LIFT_KINDS == kinds
    assert _others() == others
    assert _org_files(data_dir) == before
