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


def test_injected_lift_is_recoverable_on_real_series():
    pos = pd.read_parquet(RAW / "transactions.parquet")
    products = pd.read_parquet(RAW / "products.parquet")
    kellogg = products.loc[products.manufacturer == owners.OUR_MANUFACTURER, "upc"].tolist()
    out, truth = inject.promo_lift(pos, upcs=kellogg, n_rows=300, lift=1.5, seed=7)

    quiet = out[(out.feature == 0) & (out.display == 0) & (out.tpr_only == 0)]
    base = quiet.groupby(["store_num", "upc"]).units.median().rename("base")
    hit = truth.merge(out, on=inject.KEY).join(base, on=["store_num", "upc"])
    assert abs(np.median(hit.units / hit.base) - 1.5) < 0.15
