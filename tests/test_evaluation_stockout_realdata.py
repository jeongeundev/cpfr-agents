"""The stockout recovery command on the real data. Skipped until the raw files have been fetched.

The raw files are symlinked into a temp data_dir, so result files land in tmp_path, never under
data/. Only counts and key sets are asserted; no real value is printed.
"""

import csv
import json
from pathlib import Path

import pytest

from cpfr.evaluation import stockout

DATA = Path(__file__).parents[1] / "data"
RAW_FILES = ("transactions.parquet", "products.parquet", "stores.parquet")

pytestmark = [
    pytest.mark.realdata,
    pytest.mark.skipif(not all((DATA / "raw" / f).exists() for f in RAW_FILES), reason="real data not fetched"),
]

COLUMNS = ["kind", "event", "store_num", "upc", "start_week", "weeks", "period", "promo", "truth",
           "chain_adjusted", "store_baseline", "reason"]
TOP_KEYS = {"created_at", "manufacturer", "seed", "low_ratio", "max_gap_weeks", "dev_end", "requested",
            "events", "by_kind", "shape"}
KINDS = ["single_random", "single_low", "multi"]
METRIC_KEYS = {"scored", "unscored", "truth_units", "wape", "bias", "median_error"}
SHAPE_KEYS = {"gaps", "events", "length", "stores_per_event", "prev_ratio", "msa_per_event"}


def _org_files() -> set:
    return {p for org in ("retailer", "manufacturer") for p in (DATA / org).rglob("*")}


def test_stockout_on_real_data(tmp_path, capsys):
    (tmp_path / "raw").symlink_to(DATA / "raw")
    before = _org_files()

    code = stockout.main([str(tmp_path)])
    capsys.readouterr()  # the summary holds real aggregates; keep it out of the test log

    assert code == 0
    folder = tmp_path / "evaluation" / "stockout"
    summary = json.loads((folder / "summary.json").read_text())
    assert set(summary) == TOP_KEYS
    assert list(summary["events"]) == KINDS and all(summary["events"][k] > 0 for k in KINDS)
    assert list(summary["by_kind"]) == KINDS
    for block in summary["by_kind"].values():
        assert set(block) == {"gap", "event"}
        assert set(block["gap"]) == {"overall", "by_period", "by_promo"}
        assert set(block["event"]) == {"overall", "by_period"}
        groups = [block["gap"]["overall"], *block["gap"]["by_period"].values(), *block["gap"]["by_promo"].values(),
                  block["event"]["overall"], *block["event"]["by_period"].values()]
        for g in groups:
            assert set(g) == {"count", "chain_adjusted", "store_baseline"}
            assert all(set(g[m]) == METRIC_KEYS for m in ("chain_adjusted", "store_baseline"))
    assert list(summary["shape"]) == ["real_kellogg", "real_cereal_multi", *KINDS]
    assert all(set(g) == SHAPE_KEYS for g in summary["shape"].values())
    text = (folder / "gaps.csv").read_text()
    assert text.splitlines()[0].split(",") == COLUMNS
    rows = list(csv.DictReader(text.splitlines()))
    assert len(rows) == sum(summary["by_kind"][k]["gap"]["overall"]["count"] for k in KINDS)
    assert not any((tmp_path / org).exists() for org in ("retailer", "manufacturer"))
    assert _org_files() == before
