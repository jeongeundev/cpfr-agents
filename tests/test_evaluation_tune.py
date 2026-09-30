"""The forecast-switch tuning command on synthetic data (no key, no real data, no port).

Most tests replace `run_origin` with a fake that records the origins it is called with and the
four switch values (retailer LEVEL_WEIGHT; manufacturer LIFT_BASE, POST_PROMO, LEVEL_WEIGHT) the
organization modules hold during each call. One test runs the real `run_origin` end to end on a
2009 raw file whose two origins are both in the dev period.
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
TOP_KEYS = {"created_at", "manufacturer", "dev_end", "origins", "candidates", "by_method", "chosen"}
CANDIDATE_KEYS = {"lift_base", "post_promo", "level_weight", "scored_origins", "aborted_origins", "cells",
                  "overall", "by_source"}
ALPHAS = (0.0, 0.25, 0.5, 0.75, 1.0)
GRID = tuple((b, p, a) for b in ("current", "per_week") for p in (False, True) for a in ALPHAS)
ALPHA_KEYS = {"0.0", "0.25", "0.5", "0.75", "1.0"}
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


def _switches() -> tuple:
    return (r_forecast.LEVEL_WEIGHT, m_forecast.LIFT_BASE, m_forecast.POST_PROMO, m_forecast.LEVEL_WEIGHT)


class FakeRun:
    """Stands in for run_origin: records (as_of, retailer α, lift_base, post_promo, manufacturer α).

    A completed run returns one cell for UPC 1001 the week after as_of. Both forecasts sit far above
    the actual, so WAPE grows with the forecast: the retailer's is 10000 x (1 + |α - 0.75|) and the
    manufacturer's 10000 x (1 + |α - 0.5| + [lift_base is current] + [post_promo is off]).
    """

    def __init__(self, status="completed", raise_on=None):
        self.calls = []
        self.status = status
        self.raise_on = raise_on

    def __call__(self, data_dir, as_of):
        as_of = str(as_of)
        r_alpha, lift_base, post_promo, m_alpha = _switches()
        self.calls.append((as_of, r_alpha, lift_base, post_promo, m_alpha))
        if self.raise_on is not None and len(self.calls) == self.raise_on:
            raise RuntimeError("boom")
        if self.status != "completed":
            return {"as_of": as_of, "status": "aborted", "reason": "incomplete_forecast", "delivered": None,
                    "cells": []}
        week = (pd.Timestamp(as_of) + pd.Timedelta(days=7)).date().isoformat()
        r = 10000.0 * (1 + abs(r_alpha - 0.75))
        m = 10000.0 * (1 + abs(m_alpha - 0.5) + (lift_base == "current") + (not post_promo))
        cell = {"upc": 1001, "week_end_date": week, "retailer_forecast": r, "manufacturer_forecast": m,
                "consensus": 50.0, "source": "average", "flagged": False}
        return {"as_of": as_of, "status": "completed", "reason": "ok", "delivered": True, "cells": [cell]}


@pytest.fixture(scope="module")
def span_dir(tmp_path_factory):
    return _build(tmp_path_factory.mktemp("span"), SPAN)


# --- grid ------------------------------------------------------------------


def test_grid_order_and_types():
    assert tune.LEVEL_WEIGHTS == ALPHAS
    assert tune.CANDIDATES == GRID
    assert len(tune.CANDIDATES) == 20
    for lift_base, post_promo, level_weight in tune.CANDIDATES:
        assert isinstance(lift_base, str) and isinstance(post_promo, bool) and isinstance(level_weight, float)


# --- chooser ---------------------------------------------------------------


def _cand(lift_base, post_promo, level_weight, r_wape, m_wape, c_wape=0.0) -> dict:
    return {"lift_base": lift_base, "post_promo": post_promo, "level_weight": level_weight,
            "overall": {"retailer": {"wape": r_wape}, "manufacturer": {"wape": m_wape},
                        "consensus": {"wape": c_wape}}}


def _grid(r_wape, m_wape) -> list[dict]:
    """The 20 candidates in grid order; r_wape / m_wape map (lift_base, post_promo, α) to a WAPE."""
    return [_cand(b, p, a, r_wape(b, p, a), m_wape(b, p, a)) for b, p, a in GRID]


def test_choose_takes_lowest_wape_per_org():
    cands = _grid(lambda b, p, a: abs(a - 0.25), lambda b, p, a: 0.1 if (b, p, a) == ("per_week", True, 0.75) else 0.5)
    assert tune.choose(cands) == {"retailer": {"level_weight": 0.25},
                                  "manufacturer": {"lift_base": "per_week", "post_promo": True, "level_weight": 0.75}}


def test_choose_all_tied_keeps_the_current_model():
    cands = _grid(lambda b, p, a: 0.3, lambda b, p, a: 0.3)
    assert tune.choose(cands) == {"retailer": {"level_weight": 0.0},
                                  "manufacturer": {"lift_base": "current", "post_promo": False, "level_weight": 0.0}}


def test_choose_tie_fewer_changes_first():
    # (per_week, False, 0.0) has 1 change, (per_week, True, 0.25) has 3: the first wins.
    best = {("per_week", False, 0.0), ("per_week", True, 0.25)}
    cands = _grid(lambda b, p, a: 0.3, lambda b, p, a: 0.1 if (b, p, a) in best else 0.5)
    assert tune.choose(cands)["manufacturer"] == {"lift_base": "per_week", "post_promo": False, "level_weight": 0.0}


def test_choose_tie_same_changes_smaller_level_weight():
    # both have 2 changes; α 0.25 < 1.0.
    best = {("current", True, 1.0), ("per_week", False, 0.25)}
    cands = _grid(lambda b, p, a: 0.3, lambda b, p, a: 0.1 if (b, p, a) in best else 0.5)
    assert tune.choose(cands)["manufacturer"] == {"lift_base": "per_week", "post_promo": False, "level_weight": 0.25}


def test_choose_tie_same_changes_and_alpha_current_first():
    # both have 2 changes and α 0.5; current wins.
    best = {("per_week", False, 0.5), ("current", True, 0.5)}
    cands = _grid(lambda b, p, a: 0.3, lambda b, p, a: 0.1 if (b, p, a) in best else 0.5)
    assert tune.choose(cands)["manufacturer"] == {"lift_base": "current", "post_promo": True, "level_weight": 0.5}


def test_choose_retailer_reads_the_first_run_of_each_alpha():
    # later runs with the same α claim a better retailer WAPE; only the first run of each α counts.
    def r_wape(b, p, a):
        if (b, p) != ("current", False):
            return 0.0
        return 0.1 if a == 0.5 else 0.4

    cands = _grid(r_wape, lambda b, p, a: 0.3)
    assert tune.choose(cands)["retailer"] == {"level_weight": 0.5}


def test_choose_retailer_tie_smaller_alpha():
    cands = _grid(lambda b, p, a: 0.1 if a in (0.75, 0.25) else 0.5, lambda b, p, a: 0.3)
    assert tune.choose(cands)["retailer"] == {"level_weight": 0.25}


def test_choose_skips_null_and_ignores_consensus():
    def r_wape(b, p, a):
        return None if a == 0.0 else 0.2 + a

    def m_wape(b, p, a):
        return None if (b, p, a) == ("current", False, 0.0) else (0.1 if (b, p, a) == ("per_week", True, 1.0) else 0.5)

    cands = [dict(c, overall=dict(c["overall"], consensus={"wape": 0.0 if c["level_weight"] == 0.0 else 9.0}))
             for c in _grid(r_wape, m_wape)]
    assert tune.choose(cands) == {"retailer": {"level_weight": 0.25},
                                  "manufacturer": {"lift_base": "per_week", "post_promo": True, "level_weight": 1.0}}


def test_choose_all_null_is_null():
    assert tune.choose(_grid(lambda b, p, a: None, lambda b, p, a: None)) == {"retailer": None, "manufacturer": None}
    assert tune.choose([]) == {"retailer": None, "manufacturer": None}


# --- by_method -------------------------------------------------------------


def test_by_method_best_wape_per_value():
    def m_wape(b, p, a):
        if (b, p) == ("per_week", True):
            return None
        return round(0.1 * (b == "per_week") + 0.01 * p + a, 4)

    def r_wape(b, p, a):
        if (b, p) != ("current", False):
            return 0.0  # later runs of the same α are not read
        return None if a == 1.0 else a + 0.5

    got = tune.by_method(_grid(r_wape, m_wape))
    assert got == {
        "manufacturer": {
            "lift_base": {"current": 0.0, "per_week": 0.1},
            "post_promo": {"false": 0.0, "true": 0.01},
            "level_weight": {"0.0": 0.0, "0.25": 0.25, "0.5": 0.5, "0.75": 0.75, "1.0": 1.0},
        },
        "retailer": {"level_weight": {"0.0": 0.5, "0.25": 0.75, "0.5": 1.0, "0.75": 1.25, "1.0": None}},
    }


def test_by_method_all_null():
    got = tune.by_method(_grid(lambda b, p, a: None, lambda b, p, a: None))
    assert got["manufacturer"] == {"lift_base": {"current": None, "per_week": None},
                                   "post_promo": {"false": None, "true": None},
                                   "level_weight": dict.fromkeys(ALPHA_KEYS)}
    assert got["retailer"] == {"level_weight": dict.fromkeys(ALPHA_KEYS)}
    assert tune.by_method([]) == got


# --- command with a fake run_origin ----------------------------------------


def test_runs_only_dev_origins_with_each_candidate(span_dir, monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(tune, "run_origin", fake)
    before = _org_files(span_dir)
    saved = _switches()
    bw = (r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS)

    assert tune.main([str(span_dir)]) == 0

    assert _switches() == saved
    assert (r_forecast.BASELINE_WEEKS, m_forecast.BASELINE_WEEKS) == bw
    assert fake.calls == [(t, a, b, p, a) for b, p, a in GRID for t in SPAN_DEV]
    assert SPAN_TEST not in {c[0] for c in fake.calls}
    assert _org_files(span_dir) == before

    summary = _summary(span_dir)
    assert set(summary) == TOP_KEYS
    assert (summary["manufacturer"], summary["dev_end"]) == ("KELLOGG", "2010-12-31")
    assert summary["created_at"].endswith("+00:00")
    assert summary["origins"] == SPAN_DEV
    assert [(c["lift_base"], c["post_promo"], c["level_weight"]) for c in summary["candidates"]] == list(GRID)
    for c in summary["candidates"]:
        assert set(c) == CANDIDATE_KEYS
        assert isinstance(c["post_promo"], bool) and isinstance(c["level_weight"], float)
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (3, 0, 3)
        assert set(c["overall"]) == GROUP_KEYS
        assert set(c["by_source"]) == {"average", "manufacturer", "retailer"}
        assert all(set(g) == GROUP_KEYS for g in c["by_source"].values())
    assert summary["chosen"] == {"retailer": {"level_weight": 0.75},
                                 "manufacturer": {"lift_base": "per_week", "post_promo": True, "level_weight": 0.5}}

    by = summary["by_method"]
    assert set(by) == {"manufacturer", "retailer"}
    assert set(by["manufacturer"]) == {"lift_base", "post_promo", "level_weight"}
    assert set(by["manufacturer"]["level_weight"]) == ALPHA_KEYS
    assert set(by["retailer"]) == {"level_weight"} and set(by["retailer"]["level_weight"]) == ALPHA_KEYS
    m_best = min(c["overall"]["manufacturer"]["wape"] for c in summary["candidates"])
    assert by["manufacturer"]["lift_base"]["per_week"] == m_best < by["manufacturer"]["lift_base"]["current"]
    assert by["manufacturer"]["post_promo"]["true"] == m_best < by["manufacturer"]["post_promo"]["false"]
    assert by["manufacturer"]["level_weight"]["0.5"] == m_best
    r_best = by["retailer"]["level_weight"]["0.75"]
    assert r_best == min(by["retailer"]["level_weight"].values())


def test_constants_restored_when_a_run_raises(span_dir, monkeypatch):
    fake = FakeRun(raise_on=len(SPAN_DEV) + 1)  # first origin of the second candidate
    monkeypatch.setattr(tune, "run_origin", fake)
    saved = _switches()
    with pytest.raises(RuntimeError):
        tune.main([str(span_dir)])
    assert fake.calls[-1] == (SPAN_DEV[0], 0.25, "current", False, 0.25)
    assert _switches() == saved


def test_every_origin_aborted_exits_1(span_dir, monkeypatch):
    monkeypatch.setattr(tune, "run_origin", FakeRun(status="aborted"))
    assert tune.main([str(span_dir)]) == 1
    summary = _summary(span_dir)
    assert summary["chosen"] == {"retailer": None, "manufacturer": None}
    assert summary["by_method"]["retailer"]["level_weight"] == dict.fromkeys(ALPHA_KEYS)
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
    saved = _switches()

    assert tune.main([str(data_dir)]) == 0
    summary = _summary(data_dir)
    assert summary["origins"] == ["2009-04-08", "2009-07-08"]
    for c in summary["candidates"]:
        assert (c["scored_origins"], c["aborted_origins"], c["cells"]) == (2, 0, 2 * 2 * 13)
        assert all(c["overall"][f]["wape"] is not None for f in FORECASTS)
    assert len(summary["candidates"]) == 20
    chosen = summary["chosen"]
    assert chosen["retailer"]["level_weight"] in tune.LEVEL_WEIGHTS
    m = chosen["manufacturer"]
    assert (m["lift_base"], m["post_promo"], m["level_weight"]) in tune.CANDIDATES
    assert _switches() == saved
    assert _org_files(data_dir) == before
