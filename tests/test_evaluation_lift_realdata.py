"""The lift recovery command on the real data. Skipped until the raw files have been fetched.

The raw files are symlinked into a temp data_dir, so result files land in tmp_path, never under
data/. Only counts and key sets are asserted; no real value is printed.
"""

import csv
import json
from pathlib import Path

import pytest

from cpfr.evaluation import lift

DATA = Path(__file__).parents[1] / "data"
RAW_FILES = ("transactions.parquet", "products.parquet", "stores.parquet")

pytestmark = [
    pytest.mark.realdata,
    pytest.mark.skipif(not all((DATA / "raw" / f).exists() for f in RAW_FILES), reason="real data not fetched"),
]

COLUMNS = ["lift", "upc", "week_end_date", "period", "template_week", "units_before", "units_after",
           "realized_lift", "retailer", "manufacturer", "store_level", "retailer_reason",
           "manufacturer_reason", "store_level_reason"]
METRIC_KEYS = {"scored", "unscored", "median_estimate", "median_realized", "median_error", "median_abs_error"}


def _org_files() -> set:
    return {p for org in ("retailer", "manufacturer") for p in (DATA / org).rglob("*")}


def test_lift_on_real_data(tmp_path, capsys):
    (tmp_path / "raw").symlink_to(DATA / "raw")
    before = _org_files()

    code = lift.main([str(tmp_path)])
    capsys.readouterr()  # the summary holds real aggregates; keep it out of the test log

    assert code == 0
    folder = tmp_path / "evaluation" / "lift"
    summary = json.loads((folder / "summary.json").read_text())
    assert set(summary) == {"created_at", "manufacturer", "lifts", "seed", "events", "dev_end", "by_lift"}
    assert summary["events"] > 0
    assert set(summary["by_lift"]) == {"1.5", "3.0"}
    for block in summary["by_lift"].values():
        assert set(block) == {"overall", "by_period"} and set(block["by_period"]) == {"dev", "test"}
        assert block["overall"]["events"] == summary["events"]
        for g in (block["overall"], *block["by_period"].values()):
            assert set(g) == {"events", "retailer", "manufacturer", "store_level"}
            assert all(set(g[m]) == METRIC_KEYS for m in ("retailer", "manufacturer", "store_level"))
    text = (folder / "events.csv").read_text()
    assert text.splitlines()[0].split(",") == COLUMNS
    assert len(list(csv.DictReader(text.splitlines()))) == 2 * summary["events"]
    assert not any((tmp_path / org).exists() for org in ("retailer", "manufacturer"))
    assert _org_files() == before
