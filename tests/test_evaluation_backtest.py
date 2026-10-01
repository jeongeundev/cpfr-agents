"""The backtest command end to end on a synthetic raw file (no key, no real data, no port).

The raw file has 6 stores and 40 weeks from 2009-01-07, so the origins are weeks 13 and 26
(2009-04-08, 2009-07-08). KELLOGG 1002 sells in only 4 stores up to week 13, so ① suppresses
it and the first origin aborts with incomplete_forecast; the second completes. Both
organization stores are built from this raw file with `cpfr.data.owners`.
"""

import csv
import json

import pandas as pd
import pytest

from cpfr.data import owners
from cpfr.evaluation import backtest

WEEKS = pd.date_range("2009-01-07", periods=40, freq="7D")
STORES = [101, 102, 103, 104, 105, 106]
KELLOGG = [1001, 1002]
ORIGINS = ["2009-04-08", "2009-07-08"]

COLUMNS = ["as_of", "upc", "week_end_date", "actual", "retailer", "manufacturer", "consensus", "naive",
           "source", "flagged", "promo", "promo_kind"]
KINDS = {"both", "display", "feature", "price", "none"}
TOP_KEYS = {"created_at", "manufacturer", "horizon_weeks", "step_weeks", "origins", "scored_origins",
            "aborted_origins", "cells", "overall", "by_promo", "by_source", "by_origin", "by_period",
            "by_promo_kind", "shipment_rounding", "lift_sources"}
ORIGIN_KEYS = {"as_of", "status", "reason", "delivered", "cells"}
FORECASTS = {"retailer", "manufacturer", "consensus", "naive"}
GROUP_KEYS = {"cells"} | FORECASTS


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


def _raw(narrow_until: int) -> pd.DataFrame:
    """Store x upc x week POS; 1002 sells only in stores 101-104 up to week `narrow_until`.

    1001 is on feature in every store every 6th week (units x3); units vary by store and week.
    """
    rows = []
    for w, week in enumerate(WEEKS):
        for store in STORES:
            for upc, base, price in ((1001, 12, 3.0), (1002, 9, 3.5), (2001, 10, 3.2)):
                if upc == 1002 and w <= narrow_until and store > 104:
                    continue
                promo = upc == 1001 and w % 6 == 0
                units = (base + store % 3 + w % 4) * (3 if promo else 1)
                shelf = price * 0.8 if promo else price
                rows.append(
                    {
                        "week_end_date": week, "store_num": store, "upc": upc, "units": units,
                        "visits": units, "hhs": units, "spend": round(units * shelf, 2),
                        "price": shelf, "base_price": price, "feature": int(promo), "display": 0, "tpr_only": 0,
                    }
                )
    return pd.DataFrame(rows)


def _build(root, raw: pd.DataFrame):
    (root / "raw").mkdir(parents=True)
    raw.to_parquet(root / "raw" / "transactions.parquet")
    owners.build_retailer(_stores(), _products(), raw, root / "retailer" / "retailer.duckdb")
    owners.build_manufacturer(_products(), raw, root / "manufacturer", owners.OUR_MANUFACTURER)
    return root


def _org_files(data_dir) -> set:
    return {p.relative_to(data_dir) for org in ("retailer", "manufacturer") for p in (data_dir / org).rglob("*")}


def _outputs(data_dir) -> tuple[str, dict]:
    folder = data_dir / "evaluation" / "backtest"
    return (folder / "cells.csv").read_text(), json.loads((folder / "summary.json").read_text())


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """Two runs of main on the same data dir; returns (data_dir, org files before, [(code, csv, summary)])."""
    data_dir = _build(tmp_path_factory.mktemp("backtest"), _raw(narrow_until=13))
    before = _org_files(data_dir)
    runs = []
    for _ in range(2):
        code = backtest.main([str(data_dir)])
        runs.append((code, *_outputs(data_dir)))
    return data_dir, before, runs


def test_one_origin_scored_one_aborted(run):
    _, _, [(code, _, summary), _] = run
    assert code == 0
    assert set(summary) == TOP_KEYS
    assert (summary["manufacturer"], summary["horizon_weeks"], summary["step_weeks"]) == ("KELLOGG", 13, 13)
    assert summary["created_at"].endswith("+00:00")
    assert [o["as_of"] for o in summary["origins"]] == ORIGINS
    assert all(set(o) == ORIGIN_KEYS for o in summary["origins"])
    aborted, completed = summary["origins"]
    assert aborted == {"as_of": ORIGINS[0], "status": "aborted", "reason": "incomplete_forecast",
                       "delivered": None, "cells": 0}
    assert (completed["status"], completed["reason"], completed["delivered"]) == ("completed", "ok", True)
    assert completed["cells"] == len(KELLOGG) * 13
    assert (summary["scored_origins"], summary["aborted_origins"], summary["cells"]) == (1, 1, len(KELLOGG) * 13)


def test_summary_group_shapes(run):
    _, _, [(_, _, summary), _] = run
    groups = [summary["overall"], *summary["by_promo"].values(), *summary["by_source"].values(),
              *summary["by_origin"].values()]
    assert set(summary["by_promo"]) == {"promo", "non_promo"}
    assert set(summary["by_source"]) == {"average", "manufacturer", "retailer"}
    assert set(summary["by_origin"]) == {ORIGINS[1]}
    for g in groups:
        assert set(g) == GROUP_KEYS
        assert all(set(g[f]) == {"wape", "bias"} for f in FORECASTS)
    assert summary["overall"]["cells"] == summary["cells"]
    assert all(summary["overall"][f]["wape"] is not None for f in FORECASTS)
    # every origin here is in 2009, so all cells are dev and test is an empty group.
    assert set(summary["by_period"]) == {"dev", "test"}
    assert summary["by_period"]["dev"] == summary["overall"]
    assert summary["by_period"]["test"] == {"cells": 0, **{f: {"wape": None, "bias": None} for f in FORECASTS}}
    assert set(summary["shipment_rounding"]) == {"mean_units_per_week", "relative", "pairs"}
    assert summary["shipment_rounding"]["pairs"] > 0
    assert set(summary["by_promo_kind"]) == KINDS
    for v in summary["by_promo_kind"].values():
        assert set(v) == {"overall", "dev", "test"}
        assert all(set(g) == GROUP_KEYS for g in v.values())
        assert v["dev"] == v["overall"]
        assert v["test"]["cells"] == 0
    assert sum(v["overall"]["cells"] for v in summary["by_promo_kind"].values()) == summary["cells"]
    assert summary["by_promo_kind"]["none"]["overall"] == summary["by_promo"]["non_promo"]


def test_lift_sources_counts_the_promotion_cells(run):
    _, _, [(_, text, summary), _] = run
    rows = list(csv.DictReader(text.splitlines()))
    promo = sum(r["promo_kind"] != "none" for r in rows)
    assert promo == 2  # 1001 at weeks 30 and 36 of the completed origin
    # display is 0 in every week, so no continuous-lift fit has full rank under any LIFT_MODEL:
    # every promotion cell takes the kinds lift.
    assert summary["lift_sources"] == {"regression": 0, "kinds": promo, "price": 0}


def test_cells_file_shape(run):
    data_dir, _, [(_, text, summary), _] = run
    rows = list(csv.DictReader(text.splitlines()))
    assert text.splitlines()[0].split(",") == COLUMNS
    assert len(rows) == summary["cells"]
    assert {r["as_of"] for r in rows} == {ORIGINS[1]}
    keys = [(r["as_of"], int(r["upc"]), r["week_end_date"]) for r in rows]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)
    assert {(u, w) for _, u, w in keys} == {
        (u, (pd.Timestamp(ORIGINS[1]) + pd.Timedelta(days=7 * k)).strftime("%Y-%m-%d"))
        for u in KELLOGG for k in range(1, 14)
    }
    for r in rows:
        assert {r["flagged"], r["promo"]} <= {"true", "false"}
        assert r["promo_kind"] in KINDS
        assert (r["promo_kind"] != "none") == (r["promo"] == "true")
        assert r["source"] in {"average", "manufacturer", "retailer"}
        for col in ("upc", "actual", "naive"):
            int(r[col])
        for col in ("retailer", "manufacturer", "consensus"):
            float(r[col])  # every forecast present on every cell (same cell set, no NaN)
        assert all(r[c] != "" for c in COLUMNS)
    # naive is the actual at the origin week: flat over each UPC's 13 cells.
    assert all(len({r["naive"] for r in rows if int(r["upc"]) == u}) == 1 for u in KELLOGG)


def test_no_traces_and_same_result_twice(run):
    data_dir, before, [(code1, csv1, s1), (code2, csv2, s2)] = run
    assert _org_files(data_dir) == before
    assert code1 == code2 == 0
    assert csv1 == csv2
    assert {k: v for k, v in s1.items() if k != "created_at"} == {k: v for k, v in s2.items() if k != "created_at"}


def test_stdout_is_the_summary(tmp_path, capsys):
    data_dir = _build(tmp_path, _raw(narrow_until=13))
    assert backtest.main([str(data_dir)]) == 0
    _, summary = _outputs(data_dir)
    assert json.loads(capsys.readouterr().out) == summary


def test_every_origin_aborted_exits_1_and_still_writes(tmp_path):
    data_dir = _build(tmp_path, _raw(narrow_until=len(WEEKS)))
    assert backtest.main([str(data_dir)]) == 1
    text, summary = _outputs(data_dir)
    assert text.splitlines() == [",".join(COLUMNS)]
    assert [(o["status"], o["reason"], o["delivered"], o["cells"]) for o in summary["origins"]] == [
        ("aborted", "incomplete_forecast", None, 0)
    ] * 2
    assert (summary["scored_origins"], summary["aborted_origins"], summary["cells"]) == (0, 2, 0)
    assert summary["lift_sources"] == {"regression": 0, "kinds": 0, "price": 0}
    assert summary["by_origin"] == {}
    for g in [summary["overall"], *summary["by_promo"].values(), *summary["by_source"].values()]:
        assert g["cells"] == 0 and all(g[f] == {"wape": None, "bias": None} for f in FORECASTS)


def test_no_origin_exits_1_and_still_writes(tmp_path):
    # 20 weeks: the latest origin (week 7) has fewer than 13 sales weeks, so there is no origin.
    raw = _raw(narrow_until=0)
    data_dir = _build(tmp_path, raw[raw.week_end_date < WEEKS[20]])
    assert backtest.main([str(data_dir)]) == 1
    text, summary = _outputs(data_dir)
    assert text.splitlines() == [",".join(COLUMNS)]
    assert (summary["origins"], summary["scored_origins"], summary["cells"]) == ([], 0, 0)


def test_missing_input_exits_2(tmp_path, capsys):
    data_dir = _build(tmp_path, _raw(narrow_until=13))
    (data_dir / "manufacturer" / "promo_plan.parquet").unlink()
    (data_dir / "raw" / "transactions.parquet").unlink()
    assert backtest.main([str(data_dir)]) == 2
    err = capsys.readouterr().err
    assert "promo_plan.parquet" in err and "transactions.parquet" in err
    assert not (data_dir / "evaluation").exists()
