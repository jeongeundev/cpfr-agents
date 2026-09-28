"""The retailer store query layer reads only the retailer DB, read-only, up to the as-of week."""

import datetime as dt

import duckdb
import pandas as pd
import pytest

from cpfr.data import owners
from cpfr.retailer.store import POS_COLUMNS, RetailerStore, connect_readonly
from conftest import RETAILER_WEEKS

AS_OF = RETAILER_WEEKS[3].date()  # 2011-01-26


def test_pos_columns_are_exact(retailer_data_dir):
    pos = RetailerStore(retailer_data_dir).pos(upcs=[1001])
    assert list(pos.columns) == list(POS_COLUMNS)
    assert list(POS_COLUMNS) == [
        "store_num", "upc", "week_end_date", "units", "spend", "price", "base_price",
        "feature", "display", "tpr_only", "segment", "manufacturer", "category",
    ]
    assert "visits" not in pos.columns and "hhs" not in pos.columns


def test_pos_joins_segment_manufacturer_category(retailer_data_dir, retailer_stores, retailer_pos):
    pos = RetailerStore(retailer_data_dir).pos(upcs=[1001, 2001])
    seg = dict(zip(retailer_stores.store_id, retailer_stores.seg_value_name))
    assert (pos.segment == pos.store_num.map(seg)).all()
    assert dict(zip(pos.upc, pos.manufacturer)) == {1001: "KELLOGG", 2001: "GENERAL MI"}
    assert set(pos.category) == {"COLD CEREAL"}
    assert len(pos) == retailer_pos.upc.isin([1001, 2001]).sum()


def test_products_is_whole_table(retailer_data_dir, retailer_products):
    got = RetailerStore(retailer_data_dir).products()
    pd.testing.assert_frame_equal(
        got.sort_values("upc").reset_index(drop=True), retailer_products, check_dtype=False
    )


def test_filter_by_upcs(retailer_data_dir):
    store = RetailerStore(retailer_data_dir)
    assert set(store.pos(upcs=[1002, 5001]).upc) == {1002, 5001}
    empty = store.pos(upcs=[])
    assert empty.empty and list(empty.columns) == list(POS_COLUMNS)
    assert store.pos(upcs=[999999]).empty


def test_filter_by_category_includes_all_manufacturers(retailer_data_dir):
    pos = RetailerStore(retailer_data_dir).pos(category="COLD CEREAL")
    assert set(pos.upc) == {1001, 1002, 2001, 3001, 4001}
    assert set(pos.manufacturer) == {"KELLOGG", "GENERAL MI", "POST", "PRIVATE LABEL"}
    assert RetailerStore(retailer_data_dir).pos(category="NO SUCH").empty


def test_upcs_and_category_are_exclusive(retailer_data_dir):
    store = RetailerStore(retailer_data_dir)
    with pytest.raises(ValueError):
        store.pos()
    with pytest.raises(ValueError):
        store.pos(upcs=[1001], category="COLD CEREAL")


def test_filter_by_start_end_inclusive(retailer_data_dir):
    store = RetailerStore(retailer_data_dir)
    start, end = RETAILER_WEEKS[1].date(), RETAILER_WEEKS[3].date()
    weeks = set(store.pos(upcs=[1001], start=start, end=end).week_end_date)
    assert weeks == set(RETAILER_WEEKS[1:4])
    assert set(store.pos(upcs=[1001], start="2011-01-12", end="2011-01-12").week_end_date) == {
        RETAILER_WEEKS[1]
    }
    assert set(store.pos(upcs=[1001], start=RETAILER_WEEKS[4].date()).week_end_date) == set(
        RETAILER_WEEKS[4:]
    )
    assert set(store.pos(upcs=[1001], end=RETAILER_WEEKS[0].date()).week_end_date) == {
        RETAILER_WEEKS[0]
    }


def test_as_of_none_reads_all_weeks(retailer_data_dir):
    pos = RetailerStore(retailer_data_dir).pos(category="COLD CEREAL")
    assert set(pos.week_end_date) == set(RETAILER_WEEKS)


def test_as_of_is_inclusive_and_caps_end(retailer_data_dir):
    store = RetailerStore(retailer_data_dir, as_of=AS_OF)
    assert set(store.pos(upcs=[1001]).week_end_date) == set(RETAILER_WEEKS[:4])
    assert set(store.pos(upcs=[1001], end=RETAILER_WEEKS[5].date()).week_end_date) == set(
        RETAILER_WEEKS[:4]
    )
    assert store.pos(upcs=[1001], start=RETAILER_WEEKS[4].date()).empty
    assert RetailerStore(retailer_data_dir, as_of="2011-01-26").pos(upcs=[1001]).equals(
        store.pos(upcs=[1001])
    )


def test_rows_after_as_of_never_affect_results(tmp_path, retailer_stores, retailer_products, retailer_pos):
    """Huge sales after the as-of week (including a new UPC-week) leave results unchanged."""
    base_dir, poisoned_dir = tmp_path / "base", tmp_path / "poisoned"
    owners.build_retailer(retailer_stores, retailer_products, retailer_pos, base_dir / "retailer" / "retailer.duckdb")
    poisoned = retailer_pos.copy()
    after = poisoned.week_end_date > pd.Timestamp(AS_OF)
    poisoned.loc[after, ["units", "spend"]] = 10**9
    extra = poisoned[poisoned.week_end_date == RETAILER_WEEKS[5]].copy()
    extra["week_end_date"] = RETAILER_WEEKS[5] + pd.Timedelta(weeks=1)
    poisoned = pd.concat([poisoned, extra], ignore_index=True)
    owners.build_retailer(retailer_stores, retailer_products, poisoned, poisoned_dir / "retailer" / "retailer.duckdb")

    for kwargs in ({"upcs": [1001, 1002]}, {"category": "COLD CEREAL"}):
        got = RetailerStore(poisoned_dir, as_of=AS_OF).pos(**kwargs)
        want = RetailerStore(base_dir, as_of=AS_OF).pos(**kwargs)
        assert got.units.max() < 10**9
        assert (got.week_end_date <= pd.Timestamp(AS_OF)).all()
        pd.testing.assert_frame_equal(got, want)


def test_as_of_filter_is_applied_in_sql(retailer_data_dir, monkeypatch):
    """The as-of bound is a SQL predicate: later rows are never fetched into Python."""
    seen = []
    real_connect = duckdb.connect

    class Spy:
        def __init__(self, con):
            self._con = con

        def execute(self, sql, params=None):
            seen.append((sql, params))
            return self._con.execute(sql, params) if params is not None else self._con.execute(sql)

        def __getattr__(self, name):
            return getattr(self._con, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._con.close()

    monkeypatch.setattr(duckdb, "connect", lambda *a, **k: Spy(real_connect(*a, **k)))
    RetailerStore(retailer_data_dir, as_of=AS_OF).pos(upcs=[1001])
    pos_queries = [(sql, p) for sql, p in seen if "pos_weekly" in sql]
    assert pos_queries
    for sql, params in pos_queries:
        assert "week_end_date <=" in sql
        assert AS_OF in list(params)


def test_connection_is_read_only(retailer_data_dir):
    with connect_readonly(retailer_data_dir) as con:
        assert con.execute("select count(*) from products").fetchone()[0] == 6
        with pytest.raises(duckdb.Error):
            con.execute("create table x (a int)")
        with pytest.raises(duckdb.Error):
            con.execute("delete from pos_weekly")


def test_missing_db_is_not_created(tmp_path):
    with pytest.raises(duckdb.Error):
        RetailerStore(tmp_path).products()
    assert not (tmp_path / "retailer" / "retailer.duckdb").exists()


def test_works_with_only_retailer_dir(retailer_data_dir):
    assert {p.name for p in retailer_data_dir.iterdir()} == {"retailer"}
    assert not RetailerStore(retailer_data_dir, as_of=dt.date(2011, 1, 12)).pos(category="BAG SNACKS").empty


def test_fixture_shape(retailer_data_dir):
    """Guard the documented fixture shape that later policy tests rely on."""
    pos = RetailerStore(retailer_data_dir).pos(category="COLD CEREAL")
    selling = pos.groupby(["upc", "week_end_date", "segment"]).store_num.nunique()
    assert (selling < 5).any() and (selling >= 5).any()
    assert selling[(1001, RETAILER_WEEKS[2], "VALUE")] == 4
    assert (1002, RETAILER_WEEKS[1], "UPSCALE") not in selling.index
    assert pos.price.isna().sum() == 1 and pos.base_price.isna().sum() == 1
