"""Each organization's dataset holds only what that organization would own."""

import duckdb
import numpy as np

from cpfr.data import owners


def test_manufacturer_products_are_only_its_own(products):
    own = owners.manufacturer_products(products, "KELLOGG")
    assert set(own.manufacturer) == {"KELLOGG"}
    assert set(own.upc) == {1, 2}


def test_promo_plan_is_account_level_and_own_brand_only(products, transactions):
    plan = owners.promo_plan(products, transactions, "KELLOGG")
    assert set(plan.upc) <= {1, 2}
    # The manufacturer plans at retailer-account level, never sees store rows.
    assert "store_num" not in plan.columns
    assert "units" not in plan.columns
    assert (plan[["feature_share", "display_share", "tpr_share"]].sum(axis=1) > 0).all()


def test_promo_plan_shares_and_discount(products, transactions):
    plan = owners.promo_plan(products, transactions, "KELLOGG")
    week = transactions.week_end_date.iloc[0]
    rows = transactions[(transactions.upc == 1) & (transactions.week_end_date == week)]
    got = plan[(plan.upc == 1) & (plan.week_end_date == week)]
    if rows.feature.sum() == 0:
        assert got.empty
    else:
        assert got.feature_share.item() == rows.feature.mean()
        promo_rows = rows[rows.feature == 1]
        expected = (1 - promo_rows.price / promo_rows.base_price).mean()
        assert np.isclose(got.avg_discount.item(), expected)


def test_shipments_replenish_last_week_sales_in_cases(products, transactions):
    ship = owners.shipments(products, transactions, "KELLOGG", case_pack=12)
    assert set(ship.upc) <= {1, 2}
    assert "store_num" not in ship.columns
    assert (ship.units % 12 == 0).all()
    assert (ship.cases * 12 == ship.units).all()

    weeks = sorted(transactions.week_end_date.unique())
    sold = transactions[(transactions.upc == 1) & (transactions.week_end_date == weeks[0])].units.sum()
    shipped = ship[(ship.upc == 1) & (ship.week_end_date == weeks[1])].units.item()
    assert shipped == -(-sold // 12) * 12
    # No shipment can be derived for the first week (no prior sales), so no future leaks in.
    assert weeks[0] not in set(ship.week_end_date)


def test_retailer_db_has_pos_but_no_manufacturer_plans(tmp_path, stores, products, transactions):
    db = tmp_path / "retailer.duckdb"
    owners.build_retailer(stores, products, transactions, db)
    with duckdb.connect(str(db), read_only=True) as con:
        tables = {r[0] for r in con.execute("show tables").fetchall()}
        n = con.execute("select count(*) from pos_weekly").fetchone()[0]
    assert tables == {"stores", "products", "pos_weekly"}
    assert n == len(transactions)


def test_manufacturer_dir_has_no_competitor_or_store_data(tmp_path, products, transactions):
    out = tmp_path / "manufacturer"
    owners.build_manufacturer(products, transactions, out, "KELLOGG")
    import pandas as pd

    files = {p.name for p in out.iterdir()}
    assert files == {"products.parquet", "promo_plan.parquet", "shipments.parquet"}
    for name in files:
        df = pd.read_parquet(out / name)
        assert set(df.upc) <= {1, 2}
        assert "store_num" not in df.columns
