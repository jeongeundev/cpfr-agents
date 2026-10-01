"""The tuning command on the real data. Skipped until the data has been fetched and built.

The real files are symlinked into a temp data_dir, so the result file and every run trace land in
tmp_path, never under data/. Only counts and choices are asserted; no real value is printed.
"""

import json
from pathlib import Path

import pytest

from cpfr.evaluation import tune

DATA = Path(__file__).parents[1] / "data"
RAW = DATA / "raw" / "transactions.parquet"
DB = DATA / "retailer" / "retailer.duckdb"
M_FILES = ("products.parquet", "shipments.parquet", "promo_plan.parquet")
TOP_KEYS = {"created_at", "manufacturer", "dev_end", "origins", "min_gain", "fixed", "candidates", "chosen"}
CANDIDATE_KEYS = {"name", "lift_price", "lift_smear", "lift_half_life_weeks", "scored_origins",
                  "aborted_origins", "cells", "regression_cells", "fallback_cells", "price_cells", "overall",
                  "by_promo", "by_source", "by_promo_kind"}

pytestmark = [
    pytest.mark.realdata,
    pytest.mark.skipif(
        not (RAW.exists() and DB.exists() and all((DATA / "manufacturer" / f).exists() for f in M_FILES)),
        reason="real data not built",
    ),
]


def _org_files() -> set:
    return {p for org in ("retailer", "manufacturer") for p in (DATA / org).rglob("*")}


def test_tune_on_real_data(tmp_path, capsys):
    for sub in ("raw", "retailer", "manufacturer"):
        (tmp_path / sub).mkdir()
    (tmp_path / "raw" / "transactions.parquet").symlink_to(RAW)
    (tmp_path / "retailer" / "retailer.duckdb").symlink_to(DB)
    for name in M_FILES:
        (tmp_path / "manufacturer" / name).symlink_to(DATA / "manufacturer" / name)
    before = _org_files()

    code = tune.main([str(tmp_path)])
    capsys.readouterr()  # the summary holds real aggregates; keep it out of the test log

    assert code == 0
    summary = json.loads((tmp_path / "evaluation" / "tune" / "summary.json").read_text())
    assert len(summary["origins"]) == 7
    assert set(summary) == TOP_KEYS
    assert [c["name"] for c in summary["candidates"]] == [name for name, _ in tune.CANDIDATES]
    assert len(summary["candidates"]) == 4
    for c in summary["candidates"]:
        assert set(c) == CANDIDATE_KEYS
        assert (c["scored_origins"], c["aborted_origins"]) == (7, 0)
    chosen = summary["chosen"]["manufacturer"]
    swap = dict(tune.CANDIDATES)[chosen["name"]]
    assert (chosen["lift_price"], chosen["lift_smear"], chosen["lift_half_life_weeks"]) == (
        swap["LIFT_PRICE"], swap["LIFT_SMEAR"], swap["LIFT_HALF_LIFE_WEEKS"])
    assert _org_files() == before
