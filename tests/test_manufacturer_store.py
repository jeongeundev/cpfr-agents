"""The manufacturer store reads only its own three parquet files, bounded by the as-of week."""

import datetime as dt

import pandas as pd
import pytest

from cpfr.manufacturer.store import ManufacturerStore

WEEKS = pd.date_range("2011-01-05", periods=8, freq="7D")  # Wednesdays, 2011-01-05 .. 2011-02-23
AS_OF = WEEKS[3].date()  # 2011-01-26
UPCS = [1001, 1002]


@pytest.fixture
def mfr_dir(tmp_path):
    """A data dir holding only manufacturer/ (no retailer/ or raw/)."""
    out = tmp_path / "manufacturer"
    out.mkdir()
    pd.DataFrame(
        {
            "upc": UPCS,
            "description": ["FLAKES", "LOOPS"],
            "manufacturer": ["ACME FOODS", "ACME FOODS"],
            "category": ["COLD CEREAL", "COLD CEREAL"],
            "sub_category": ["ADULT", "KIDS"],
            "product_size": ["12 OZ", "10 OZ"],
        }
    ).to_parquet(out / "products.parquet")
    # Shipments start at the second week, like the real derivation.
    ship = pd.DataFrame(
        [(u, w, i + 1, (i + 1) * 12) for u in UPCS for i, w in enumerate(WEEKS[1:])],
        columns=["upc", "week_end_date", "cases", "units"],
    )
    ship.to_parquet(out / "shipments.parquet")
    promo = pd.DataFrame(
        [(u, w, 0.5, 0.0, 0.25, 0.1) for u in UPCS for w in WEEKS[::2]],
        columns=["upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"],
    )
    promo.to_parquet(out / "promo_plan.parquet")
    return tmp_path


def _dates(df):
    return sorted({d.date() for d in pd.to_datetime(df.week_end_date)})


def test_only_manufacturer_dir_exists(mfr_dir):
    assert sorted(p.name for p in mfr_dir.iterdir()) == ["manufacturer"]
    store = ManufacturerStore(mfr_dir)
    assert len(store.products()) == 2
    assert not store.shipments().empty and not store.promo_plan().empty


def test_manufacturer_name_comes_from_products(mfr_dir):
    assert ManufacturerStore(mfr_dir).manufacturer == "ACME FOODS"


def test_as_of_is_a_date(mfr_dir):
    assert ManufacturerStore(mfr_dir, "2011-01-26").as_of == AS_OF
    assert ManufacturerStore(mfr_dir, AS_OF).as_of == AS_OF
    assert ManufacturerStore(mfr_dir).as_of is None


def test_shipments_include_as_of_plus_7_and_exclude_plus_14(mfr_dir):
    got = _dates(ManufacturerStore(mfr_dir, AS_OF).shipments())
    assert AS_OF + dt.timedelta(days=7) in got
    assert AS_OF + dt.timedelta(days=14) not in got
    assert max(got) == AS_OF + dt.timedelta(days=7)
    assert got == [w.date() for w in WEEKS[1:5]]


def test_shipments_as_of_bound_wins_over_later_end(mfr_dir):
    got = ManufacturerStore(mfr_dir, AS_OF).shipments(end=WEEKS[-1].date())
    assert max(_dates(got)) == AS_OF + dt.timedelta(days=7)


def test_promo_plan_ignores_as_of(mfr_dir):
    bounded = ManufacturerStore(mfr_dir, AS_OF).promo_plan()
    unbounded = ManufacturerStore(mfr_dir).promo_plan()
    pd.testing.assert_frame_equal(bounded, unbounded)
    assert max(_dates(bounded)) > AS_OF + dt.timedelta(days=7)


def test_no_as_of_reads_everything(mfr_dir):
    store = ManufacturerStore(mfr_dir)
    assert len(store.shipments()) == len(UPCS) * (len(WEEKS) - 1)
    assert len(store.promo_plan()) == len(UPCS) * len(WEEKS[::2])


def test_filters_upcs_start_end_inclusive(mfr_dir):
    store = ManufacturerStore(mfr_dir)
    for query in (store.shipments, store.promo_plan):
        assert set(query(upcs=[1002]).upc) == {1002}
        assert query(upcs=[]).empty
        assert query(upcs=[999]).empty
        got = query(upcs=[1001], start=WEEKS[2].date(), end="2011-02-02")
        assert set(got.upc) == {1001}
        assert min(_dates(got)) >= WEEKS[2].date() and max(_dates(got)) <= WEEKS[4].date()
    ship = store.shipments(start=WEEKS[2].date(), end=WEEKS[4].date())
    assert _dates(ship) == [w.date() for w in WEEKS[2:5]]


def test_is_week_end_follows_7_day_grid(mfr_dir):
    store = ManufacturerStore(mfr_dir)
    assert store.is_week_end(WEEKS[0].date())
    assert store.is_week_end("2011-02-23")
    assert store.is_week_end("2010-12-29")  # on the grid, outside the data range
    assert store.is_week_end("2011-06-01")
    assert not store.is_week_end("2011-01-06")
    assert not store.is_week_end("2011-01-11")


def test_missing_manufacturer_dir_fails(tmp_path):
    with pytest.raises(Exception):
        ManufacturerStore(tmp_path).products()
    assert list(tmp_path.iterdir()) == []


def test_last_week_is_latest_shipment_week_regardless_of_as_of(mfr_dir):
    assert ManufacturerStore(mfr_dir).last_week == WEEKS[-1].date()
    assert ManufacturerStore(mfr_dir, AS_OF).last_week == WEEKS[-1].date()
    assert ManufacturerStore(mfr_dir, WEEKS[0].date()).last_week == WEEKS[-1].date()
    assert isinstance(ManufacturerStore(mfr_dir).last_week, dt.date)


def test_policy_uses_last_shipment_week_when_as_of_is_none(mfr_dir):
    from cpfr.manufacturer import policy

    store = ManufacturerStore(mfr_dir)
    effective = store.as_of or store.last_week
    assert effective == WEEKS[-1].date()
    got = policy.compute(policy.SHIPMENTS, {}, store.shipments(), effective)
    assert max(_dates(got)) == WEEKS[-1].date()
    horizon = policy.horizon_end(effective)
    assert horizon == WEEKS[-1].date() + dt.timedelta(days=91)
    assert policy.decide(policy.PROMO_PLAN, {"end": str(horizon)}, set(UPCS), horizon) == ("allow", "ok")
