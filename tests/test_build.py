"""Checks against the real dunnhumby file. Skipped until `python -m cpfr.data.fetch` has run."""

from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from cpfr.data import build, inject, owners

RAW = Path(__file__).parents[1] / "data" / "raw"
pytestmark = [
    pytest.mark.realdata,
    pytest.mark.skipif(not (RAW / "transactions.parquet").exists(), reason="source file not fetched"),
]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("data")
    build.build(RAW, out)
    return out


def test_retailer_holds_all_brands(built):
    with duckdb.connect(str(built / "retailer/retailer.duckdb"), read_only=True) as con:
        assert con.execute("select count(*) from pos_weekly").fetchone()[0] == 524_950
        assert con.execute("select count(distinct manufacturer) from products").fetchone()[0] > 5


def test_manufacturer_holds_only_kellogg(built):
    products = pd.read_parquet(RAW / "products.parquet")
    kellogg = set(products.loc[products.manufacturer == owners.OUR_MANUFACTURER, "upc"])
    assert len(kellogg) == 3
    for f in (built / "manufacturer").iterdir():
        df = pd.read_parquet(f)
        assert set(df.upc) <= kellogg
        assert "store_num" not in df.columns


def test_injected_promo_week_copies_a_real_campaign():
    pos = pd.read_parquet(RAW / "transactions.parquet")
    products = pd.read_parquet(RAW / "products.parquet")
    kellogg = products.loc[products.manufacturer == owners.OUR_MANUFACTURER, "upc"].tolist()
    eligible = inject.eligible_weeks(pos, kellogg)
    assert len(eligible) > 0
    upc, week = eligible.iloc[len(eligible) // 2]
    lift = 1.5
    out, truth = inject.promo_lift(pos, upc=upc, week=week, lift=lift, seed=7)

    target = out[(out.upc == upc) & (out.week_end_date == week)].set_index("store_num")
    assert (target.feature == 1).mean() >= 0.5

    tpl = pos[(pos.upc == upc) & (pos.week_end_date == truth.template_week.iloc[0])].set_index("store_num")
    shared = target.index.intersection(tpl.index)
    assert len(shared) > 0
    flags = ["feature", "display", "tpr_only"]
    assert (target.loc[shared, flags].to_numpy() == tpl.loc[shared, flags].to_numpy()).all()

    disc = 1 - tpl.price / tpl.base_price
    t = target.loc[shared]
    check = t[flags].ne(0).any(axis=1) & t.base_price.notna() & np.isfinite(disc.loc[shared])
    assert check.any()
    expected = t.base_price[check] * (1 - disc.loc[shared][check])
    assert (np.abs(t.price[check] - expected) <= 0.005 + 1e-9).all()

    realized = truth.realized_lift.iloc[0]
    assert 1 < realized <= lift * 1.01
