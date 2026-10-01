"""The backtest command on the real data. Skipped until the data has been fetched and built.

The real files are symlinked into a temp data_dir, so result files and every run trace land in
tmp_path, never under data/. Only counts are asserted; no real value is printed.
"""

import json
from pathlib import Path

import pytest

from cpfr.evaluation import backtest

DATA = Path(__file__).parents[1] / "data"
RAW = DATA / "raw" / "transactions.parquet"
DB = DATA / "retailer" / "retailer.duckdb"
M_FILES = ("products.parquet", "shipments.parquet", "promo_plan.parquet")

pytestmark = [
    pytest.mark.realdata,
    pytest.mark.skipif(
        not (RAW.exists() and DB.exists() and all((DATA / "manufacturer" / f).exists() for f in M_FILES)),
        reason="real data not built",
    ),
]


def _org_files() -> set:
    return {p for org in ("retailer", "manufacturer") for p in (DATA / org).rglob("*")}


def test_backtest_on_real_data(tmp_path, capsys):
    for sub in ("raw", "retailer", "manufacturer"):
        (tmp_path / sub).mkdir()
    (tmp_path / "raw" / "transactions.parquet").symlink_to(RAW)
    (tmp_path / "retailer" / "retailer.duckdb").symlink_to(DB)
    for name in M_FILES:
        (tmp_path / "manufacturer" / name).symlink_to(DATA / "manufacturer" / name)
    before = _org_files()

    code = backtest.main([str(tmp_path)])
    capsys.readouterr()  # the summary holds real aggregates; keep it out of the test log

    assert code == 0
    summary = json.loads((tmp_path / "evaluation" / "backtest" / "summary.json").read_text())
    assert len(summary["origins"]) == 11
    assert summary["scored_origins"] >= 1
    assert summary["cells"] == summary["scored_origins"] * 39
    assert set(summary["by_period"]) == {"dev", "test"}
    assert summary["by_period"]["dev"]["cells"] + summary["by_period"]["test"]["cells"] == summary["cells"]
    assert set(summary["by_promo_kind"]) == {"both", "display", "feature", "price", "none"}
    lines = (tmp_path / "evaluation" / "backtest" / "cells.csv").read_text().splitlines()
    assert len(lines) == summary["cells"] + 1
    assert _org_files() == before
