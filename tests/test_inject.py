"""Semi-synthetic injection: known effects planted into real series, returned as truth."""

import numpy as np
import pandas as pd
import pytest

from cpfr.data import inject

KEY = ["store_num", "upc", "week_end_date"]
FLAGS = ["feature", "display", "tpr_only"]
W = pd.date_range("2010-01-06", periods=6, freq="7D")


def _row(week, store, upc, units=10, price=3.0, base=3.0, flags=(0, 0, 0)):
    return {
        "week_end_date": week,
        "store_num": store,
        "upc": upc,
        "units": units,
        "visits": units,
        "hhs": units,
        "spend": round(units * price, 2) if not np.isnan(price) else np.nan,
        "price": price,
        "base_price": base,
        "feature": flags[0],
        "display": flags[1],
        "tpr_only": flags[2],
    }


def _pos(template=None, target=None, extra=()):
    """UPC 1: W0 campaign template (stores 1-3), W1 quiet target (stores 1-4), W2 one display, W3 quiet but no sales.

    UPC 2: quiet weeks only (no campaign). `template`/`target` override rows by store number.
    """
    tpl = {
        1: dict(price=2.4, flags=(1, 1, 0)),
        2: dict(price=2.7, flags=(1, 0, 0)),
        3: dict(price=3.0, flags=(0, 0, 0)),
    }
    tpl.update(template or {})
    tgt = {s: dict(units=9 + s) for s in (1, 2, 3, 4)}
    for s, kw in (target or {}).items():
        tgt[s] = {**tgt[s], **kw}
    rows = [_row(W[0], s, 1, **kw) for s, kw in tpl.items()]
    rows += [_row(W[1], s, 1, **kw) for s, kw in tgt.items()]
    rows += [_row(W[2], s, 1, flags=(0, int(s == 1), 0)) for s in (1, 2, 3, 4)]
    rows += [_row(W[3], s, 1, units=0) for s in (1, 2, 3, 4)]
    rows += [_row(w, s, 2, units=5) for w in W[:4] for s in (1, 2, 3, 4)]
    rows += list(extra)
    return pd.DataFrame(rows)


def _target(out, week=W[1]):
    return out[(out.upc == 1) & (out.week_end_date == week)].set_index("store_num").sort_index()


def test_eligible_weeks_are_quiet_weeks_with_sales():
    got = inject.eligible_weeks(_pos(), upcs=[1, 2])
    expected = pd.DataFrame({"upc": [1, 2, 2, 2, 2], "week_end_date": [W[1], *W[:4]]})
    assert list(got.columns) == ["upc", "week_end_date"]
    assert got.upc.tolist() == expected.upc.tolist()
    assert got.week_end_date.tolist() == expected.week_end_date.tolist()
    assert inject.eligible_weeks(_pos(), upcs=[1]).week_end_date.tolist() == [W[1]]


def test_promo_lift_copies_template_flags_and_discount_per_store():
    pos = _pos()
    out, _ = inject.promo_lift(pos, upc=1, week=W[1], lift=1.5, seed=0)
    t = _target(out)
    assert t[FLAGS].values.tolist() == [[1, 1, 0], [1, 0, 0], [0, 0, 0], [1, 0, 0]]
    # 10*1.5=15, 11*1.5=16.5 -> 16, store 3 untouched, 13*1.5=19.5 -> 20 (numpy rounding)
    assert t.units.tolist() == [15, 16, 12, 20]
    # store 1 disc 0.2, store 2 disc 0.1, store 3 unchanged, store 4 template mean (0.2+0.1)/2
    assert t.price.tolist() == pytest.approx([2.4, 2.7, 3.0, 2.55])
    assert t.spend.tolist() == pytest.approx([36.0, 43.2, 36.0, 51.0])
    assert (t.feature == 1).mean() >= 0.5
    assert out.units.dtype == pos.units.dtype


def test_truth_row():
    out, truth = inject.promo_lift(_pos(), upc=1, week=W[1], lift=1.5, seed=0)
    assert list(truth.columns) == [
        "upc",
        "week_end_date",
        "lift",
        "realized_lift",
        "units_before",
        "units_after",
        "template_week",
    ]
    assert len(truth) == 1
    r = truth.iloc[0]
    assert r.upc == 1 and r.week_end_date == W[1] and r.template_week == W[0]
    assert r.lift == 1.5
    assert int(r.units_before) == 46 and int(r.units_after) == 63
    assert r.realized_lift == pytest.approx(63 / 46)
    assert int(r.units_after) == int(_target(out).units.sum())


@pytest.mark.parametrize(
    "bad",
    [dict(base=np.nan), dict(base=0.0), dict(price=np.nan)],
    ids=["base-nan", "base-zero", "price-nan"],
)
def test_missing_template_discount_falls_back_to_template_mean(bad):
    pos = _pos(template={2: {"price": 2.7, "flags": (1, 0, 0), **bad}})
    out, _ = inject.promo_lift(pos, upc=1, week=W[1], lift=1.5, seed=0)
    # only store 1 (0.2) has a finite discount among flagged template stores
    assert _target(out).price.tolist() == pytest.approx([2.4, 2.4, 3.0, 2.4])


def test_no_finite_template_discount_keeps_price():
    pos = _pos(template={1: dict(price=np.nan, flags=(1, 1, 0)), 2: dict(price=np.nan, flags=(1, 0, 0))})
    out, _ = inject.promo_lift(pos, upc=1, week=W[1], lift=1.5, seed=0)
    t = _target(out)
    assert t.price.tolist() == [3.0, 3.0, 3.0, 3.0]
    assert t.units.tolist() == [15, 16, 12, 20]
    assert t.spend.tolist() == pytest.approx([45.0, 48.0, 36.0, 60.0])


def test_target_row_without_base_price_keeps_price():
    pos = _pos(target={1: dict(base=np.nan), 2: dict(base=np.nan, price=np.nan)})
    out, _ = inject.promo_lift(pos, upc=1, week=W[1], lift=1.5, seed=0)
    t = _target(out)
    assert t.feature.tolist() == [1, 1, 0, 1]
    assert t.units.tolist() == [15, 16, 12, 20]
    assert t.price.iloc[0] == 3.0 and np.isnan(t.price.iloc[1])
    assert t.spend.iloc[0] == 45.0 and np.isnan(t.spend.iloc[1])


def test_other_rows_and_input_untouched():
    pos = _pos()
    snapshot = pos.copy()
    out, _ = inject.promo_lift(pos, upc=1, week=W[1], lift=3.0, seed=0)
    pd.testing.assert_frame_equal(pos, snapshot)
    assert len(out) == len(pos)
    assert out.dtypes.equals(pos.dtypes)
    other = ~((pos.upc == 1) & (pos.week_end_date == W[1]))
    pd.testing.assert_frame_equal(out[other], pos[other])
    assert out.visits.equals(pos.visits) and out.hhs.equals(pos.hhs)


def test_campaign_share_of_exactly_half_counts_and_below_does_not():
    half = [_row(W[4], s, 1, price=2.4, flags=(int(s <= 2), 0, 0)) for s in (1, 2, 3, 4)]
    third = [_row(W[5], s, 1, price=2.4, flags=(int(s == 1), 0, 0)) for s in (1, 2, 3)]
    # drop the W0 campaign so only W4 (share 0.5) and W5 (share 1/3) remain
    pos = _pos(extra=half + third)
    pos = pos[~((pos.upc == 1) & (pos.week_end_date == W[0]))].reset_index(drop=True)
    picked = {inject.promo_lift(pos, upc=1, week=W[1], lift=1.5, seed=s)[1].template_week.iloc[0] for s in range(10)}
    assert picked == {W[4]}


def test_template_choice_is_seeded_and_independent_of_lift():
    second = [_row(W[4], s, 1, price=2.1, flags=(1, 0, 0)) for s in (1, 2, 3, 4)]
    pos = _pos(extra=second)
    a, ta = inject.promo_lift(pos, upc=1, week=W[1], lift=1.5, seed=3)
    b, tb = inject.promo_lift(pos, upc=1, week=W[1], lift=1.5, seed=3)
    assert a.equals(b) and ta.equals(tb)
    weeks = [inject.promo_lift(pos, upc=1, week=W[1], lift=1.5, seed=s)[1].template_week.iloc[0] for s in range(20)]
    assert set(weeks) == {W[0], W[4]}
    for s in range(20):
        t15 = inject.promo_lift(pos, upc=1, week=W[1], lift=1.5, seed=s)[1]
        t30 = inject.promo_lift(pos, upc=1, week=W[1], lift=3.0, seed=s)[1]
        assert t15.template_week.iloc[0] == t30.template_week.iloc[0]


@pytest.mark.parametrize(
    "upc, week",
    [(1, W[2]), (1, W[3]), (1, W[0])],
    ids=["one-display", "no-sales", "campaign-week"],
)
def test_promo_lift_rejects_ineligible_week(upc, week):
    with pytest.raises(ValueError):
        inject.promo_lift(_pos(), upc=upc, week=week, lift=1.5, seed=0)


def test_promo_lift_rejects_upc_without_campaign():
    with pytest.raises(ValueError):
        inject.promo_lift(_pos(), upc=2, week=W[1], lift=1.5, seed=0)


def test_stockouts_remove_consecutive_weeks(transactions):
    out, truth = inject.stockouts(transactions, upcs=[1], n_runs=2, run_weeks=3, seed=4)
    assert len(truth) == 6
    assert set(truth.upc) == {1}
    assert truth.merge(out, on=KEY).empty
    assert len(out) == len(transactions) - 6
    for _, run in truth.groupby(["store_num", "run"]):
        gaps = run.week_end_date.sort_values().diff().dropna().dt.days
        assert (gaps == 7).all()
