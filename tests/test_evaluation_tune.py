"""The baseline-weeks tuning command on synthetic data (no key, no real data, no port).

Most tests replace `run_origin` with a fake that records the origins it is called with and the
BASELINE_WEEKS values both organization modules hold during each call. One test runs the real
`run_origin` end to end on a 2009 raw file whose two origins are both in the dev period.
"""

import json
from datetime import date

import pandas as pd
import pytest

import cpfr.manufacturer.forecast as m_forecast
import cpfr.retailer.forecast as r_forecast
from cpfr.data import owners
from cpfr.evaluation import tune
from cpfr.evaluation.metrics import DEV_END

STORES = [101, 102, 103, 104, 105, 106]
TOP_KEYS = {"created_at", "manufacturer", "dev_end", "origins", "candidates", "chosen"}
CANDIDATE_KEYS = {"baseline_weeks", "scored_origins", "aborted_origins", "cells", "overall", "by_source"}
FORECASTS = {"retailer", "manufacturer", "consensus", "naive"}
GROUP_KEYS = {"cells"} | FORECASTS
NULL_GROUP = {"cells": 0, **{f: {"wape": None, "bias": None} for f in FORECASTS}}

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


class FakeRun:
    """Stands in for run_origin: records (as_of, retailer N, manufacturer N) per call.

    A completed run returns one cell for UPC 1001 the week after as_of whose retailer forecast is
    the same for every N and whose manufacturer forecast is 1000 * N.
    """

    def __init__(self, status="completed", raise_on=None):
        self.calls = []
        self.status = status
        self.raise_on = raise_on

    def __call__(self, data_dir, as_of):
        as_of = str(as_of)
        self.calls.append((as_of, r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS))
        if self.raise_on is not None and len(self.calls) == self.raise_on:
            raise RuntimeError("boom")
        if self.status != "completed":
            return {"as_of": as_of, "status": "aborted", "reason": "incomplete_forecast", "delivered": None,
                    "cells": []}
        n = r_forecast.BASELINE_WEEKS
        week = (pd.Timestamp(as_of) + pd.Timedelta(days=7)).date().isoformat()
        cell = {"upc": 1001, "week_end_date": week, "retailer_forecast": 50.0,
                "manufacturer_forecast": 1000.0 * n, "consensus": 50.0, "source": "average", "flagged": False}
        return {"as_of": as_of, "status": "completed", "reason": "ok", "delivered": True, "cells": [cell]}


@pytest.fixture(scope="module")
def span_dir(tmp_path_factory):
    return _build(tmp_path_factory.mktemp("span"), SPAN)


# --- chooser ---------------------------------------------------------------


def _cand(n: int, r_wape, m_wape, c_wape=0.0) -> dict:
    return {"baseline_weeks": n, "overall": {"retailer": {"wape": r_wape}, "manufacturer": {"wape": m_wape},
                                              "consensus": {"wape": c_wape}}}


def test_choose_takes_lowest_wape_per_org():
    got = tune.choose([_cand(3, 0.4, 0.1), _cand(5, 0.2, 0.3), _cand(8, 0.3, 0.2), _cand(13, 0.5, 0.4)])
    assert got == {"retailer": 5, "manufacturer": 3}


def test_choose_tie_goes_to_larger_n():
    got = tune.choose([_cand(3, 0.2, 0.1), _cand(5, 0.2, 0.3), _cand(8, 0.3, 0.1), _cand(13, 0.2, 0.4)])
    assert got == {"retailer": 13, "manufacturer": 8}


def test_choose_skips_null_and_ignores_consensus():
    got = tune.choose([_cand(3, None, 0.5, c_wape=0.0), _cand(5, 0.9, None), _cand(8, None, None)])
    assert got == {"retailer": 5, "manufacturer": 3}


def test_choose_all_null_is_null():
    assert tune.choose([_cand(n, None, None) for n in tune.CANDIDATES]) == {"retailer": None, "manufacturer": None}
    assert tune.choose([]) == {"retailer": None, "manufacturer": None}


# --- command with a fake run_origin ----------------------------------------


def test_runs_only_dev_origins_with_each_candidate(span_dir, monkeypatch):
    assert tune.CANDIDATES == (3, 5, 8, 13)
    fake = FakeRun()
    monkeypatch.setattr(tune, "run_origin", fake)
    before = _org_files(span_dir)
    r0, m0 = r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS

    assert tune.main([str(span_dir)]) == 0

    assert (r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS) == (r0, m0)
    assert fake.calls == [(t, n, n) for n in tune.CANDIDATES for t in SPAN_DEV]
    assert SPAN_TEST not in {c[0] for c in fake.calls}
    assert _org_files(span_dir) == before

    summary = _summary(span_dir)
    assert set(summary) == TOP_KEYS
    assert (summary["manufacturer"], summary["dev_end"]) == ("KELLOGG", "2010-12-31")
    assert summary["created_at"].endswith("+00:00")
    assert summary["origins"] == SPAN_DEV
    assert [c["baseline_weeks"] for c in summary["candidates"]] == list(tune.CANDIDATES)
    for c in summary["candidates"]:
        assert set(c) == CANDIDATE_KEYS
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (3, 0, 3)
        assert set(c["overall"]) == GROUP_KEYS
        assert set(c["by_source"]) == {"average", "manufacturer", "retailer"}
        assert all(set(g) == GROUP_KEYS for g in c["by_source"].values())
    # retailer WAPE ties across N -> larger N; manufacturer forecast grows with N -> smallest N.
    assert summary["chosen"] == {"retailer": 13, "manufacturer": 3}


def test_constants_restored_when_a_run_raises(span_dir, monkeypatch):
    fake = FakeRun(raise_on=len(SPAN_DEV) + 1)  # first origin of the second candidate
    monkeypatch.setattr(tune, "run_origin", fake)
    r0, m0 = r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS
    with pytest.raises(RuntimeError):
        tune.main([str(span_dir)])
    assert fake.calls[-1] == (SPAN_DEV[0], 5, 5)
    assert (r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS) == (r0, m0)


def test_every_origin_aborted_exits_1(span_dir, monkeypatch):
    monkeypatch.setattr(tune, "run_origin", FakeRun(status="aborted"))
    assert tune.main([str(span_dir)]) == 1
    summary = _summary(span_dir)
    assert summary["chosen"] == {"retailer": None, "manufacturer": None}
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
    assert summary["chosen"] == {"retailer": None, "manufacturer": None}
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
    r0, m0 = r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS

    assert tune.main([str(data_dir)]) == 0
    summary = _summary(data_dir)
    assert summary["origins"] == ["2009-04-08", "2009-07-08"]
    for c in summary["candidates"]:
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (2, 0, 2 * 2 * 13)
        assert all(c["overall"][f]["wape"] is not None for f in FORECASTS)
    assert set(summary["chosen"].values()) <= set(tune.CANDIDATES)
    assert (r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS) == (r0, m0)
    assert _org_files(data_dir) == before
