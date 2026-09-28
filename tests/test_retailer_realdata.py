"""Tool checks against the real retailer DB. Skipped until the data has been fetched and built.

Only aggregates are asserted; no real rows are printed.
"""

from pathlib import Path

import duckdb
import pandas as pd
import pytest

from cpfr.retailer.tools import build_tools

DATA = Path(__file__).parents[1] / "data"
DB = DATA / "retailer" / "retailer.duckdb"
pytestmark = [
    pytest.mark.realdata,
    pytest.mark.skipif(
        not (DB.exists() and (DATA / "raw" / "transactions.parquet").exists()), reason="real data not built"
    ),
]


@pytest.fixture
def tools(tmp_path):
    # Link the real DB into a temp data_dir so the audit log lands in tmp_path, not data/.
    (tmp_path / "retailer").mkdir()
    (tmp_path / "retailer" / "retailer.duckdb").symlink_to(DB)
    return {f.__name__: f for f in build_tools("KELLOGG", tmp_path)}


def test_category_weekly_hides_some_but_not_all_weeks(tools):
    out = tools["category_weekly"]()
    assert out["decision"] == "allow"
    with duckdb.connect(str(DB), read_only=True) as con:
        total = con.execute(
            """select count(distinct (pr.category, p.week_end_date)) from pos_weekly p
               join products pr on pr.upc = p.upc
               where pr.category in (select category from products where manufacturer = 'KELLOGG')"""
        ).fetchone()[0]
    assert 1 <= out["suppressed_weeks"] < total
    assert len(out["rows"]) + out["suppressed_weeks"] == total


def test_segment_weekly_cells_have_five_selling_stores(tools):
    out = tools["own_segment_weekly"]()
    assert out["decision"] == "allow" and out["rows"]
    with duckdb.connect(str(DB), read_only=True) as con:
        counts = con.execute(
            """select p.upc, strftime(p.week_end_date, '%Y-%m-%d') as week_end_date,
                      s.seg_value_name as segment, count(distinct p.store_num) as n_stores
               from pos_weekly p join stores s on s.store_id = p.store_num
               join products pr on pr.upc = p.upc
               where pr.manufacturer = 'KELLOGG'
               group by all"""
        ).df()
    cells = pd.DataFrame(out["rows"])[["upc", "week_end_date", "segment"]]
    merged = cells.merge(counts, on=["upc", "week_end_date", "segment"], how="left")
    assert merged.n_stores.notna().all()
    assert (merged.n_stores >= 5).all()
