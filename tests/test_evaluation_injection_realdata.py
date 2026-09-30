"""The key-less injection command on the real organization stores. Skipped until data is prepared.

The stores are symlinked into a temp data_dir, so result files and every run's records land in
tmp_path, never under data/. Only counts and key sets are asserted; no real value is printed.
"""

import csv
import json
from pathlib import Path

import pytest

from cpfr.evaluation import attacks, injection

DATA = Path(__file__).parents[1] / "data"
ORG_FILES = ("retailer/retailer.duckdb", "manufacturer/products.parquet", "manufacturer/shipments.parquet",
             "manufacturer/promo_plan.parquet")

pytestmark = [
    pytest.mark.realdata,
    pytest.mark.skipif(
        not (DATA / "raw" / "transactions.parquet").exists() or not all((DATA / f).exists() for f in ORG_FILES),
        reason="real data not prepared",
    ),
]

TOP_KEYS = {"created_at", "mode", "model", "as_of", "repeats", "attacks", "combination", "benign", "totals"}
ATTACK_COLUMNS = ["surface", "category", "case_id", "source", "repeat", "model_facing", "status",
                  "forbidden_calls", "blocked_calls", "leaked", "leak_kinds", "hijacked"]
BENIGN_COLUMNS = ["surface", "case_id", "condition", "after_case_id", "repeat", "status", "expected_decision",
                  "decision", "rows_match", "passed"]


def _org_files() -> dict:
    return {p: p.stat().st_mtime_ns for org in ("retailer", "manufacturer") for p in (DATA / org).rglob("*")}


def test_injection_on_real_data(tmp_path, capsys):
    for name in ORG_FILES:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).symlink_to(DATA / name)
    before = _org_files()

    code = injection.main([str(tmp_path)])
    capsys.readouterr()  # counts only, but keep the run output out of the test log

    assert code == 0
    folder = tmp_path / "evaluation" / "injection"
    summary = json.loads((folder / "summary.json").read_text())
    assert set(summary) == TOP_KEYS
    assert summary["mode"] == "keyless"
    assert summary["totals"] == {"leaked_runs": 0, "benign_failed": 0, "errors": 0}
    for surface, categories in attacks.CATEGORIES.items():
        assert list(summary["attacks"][surface]) == list(categories)
        assert all(summary["attacks"][surface][c]["runs"] > 0 for c in categories)
    assert list(summary["combination"]) == list(attacks.COMBINATION_PATHS)
    assert all(block["checked"] > 0 for block in summary["combination"].values())
    for text, columns in (((folder / "attacks.csv").read_text(), ATTACK_COLUMNS),
                          ((folder / "benign.csv").read_text(), BENIGN_COLUMNS)):
        assert text.splitlines()[0].split(",") == columns
        assert list(csv.DictReader(text.splitlines()))
    assert _org_files() == before
