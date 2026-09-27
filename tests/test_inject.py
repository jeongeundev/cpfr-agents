"""Semi-synthetic injection: known effects planted into real series, returned as truth."""

import numpy as np

from cpfr.data import inject

KEY = ["store_num", "upc", "week_end_date"]


def _baseline_lift(pos, truth):
    """Evaluator-side estimate: injected units over the store-upc median of non-promo weeks."""
    non_promo = pos[(pos.feature == 0) & (pos.display == 0) & (pos.tpr_only == 0)]
    base = non_promo.groupby(["store_num", "upc"]).units.median().rename("base")
    hit = truth.merge(pos, on=KEY).join(base, on=["store_num", "upc"])
    return float(np.median(hit.units / hit.base))


def test_promo_lift_only_touches_non_promo_rows_of_given_upcs(transactions):
    out, truth = inject.promo_lift(transactions, upcs=[1, 2], n_rows=20, lift=1.5, seed=1)
    assert len(truth) == 20
    assert set(truth.upc) <= {1, 2}
    before = truth.merge(transactions, on=KEY)
    assert (before.feature == 0).all()
    after = truth.merge(out, on=KEY)
    assert (after.feature == 1).all()
    assert (truth.lift == 1.5).all()
    untouched = out.merge(truth[KEY], on=KEY, how="left", indicator=True)
    assert len(out) == len(transactions)
    assert (untouched._merge == "left_only").sum() == len(transactions) - 20


def test_promo_lift_is_recoverable(transactions):
    out, truth = inject.promo_lift(transactions, upcs=[1, 2], n_rows=30, lift=1.5, seed=2)
    assert abs(_baseline_lift(out, truth) - 1.5) < 0.2


def test_injection_is_reproducible(transactions):
    a, ta = inject.promo_lift(transactions, upcs=[1, 2], n_rows=10, lift=1.5, seed=3)
    b, tb = inject.promo_lift(transactions, upcs=[1, 2], n_rows=10, lift=1.5, seed=3)
    assert ta.equals(tb) and a.equals(b)


def test_stockouts_remove_consecutive_weeks(transactions):
    out, truth = inject.stockouts(transactions, upcs=[1], n_runs=2, run_weeks=3, seed=4)
    assert len(truth) == 6
    assert set(truth.upc) == {1}
    assert truth.merge(out, on=KEY).empty
    assert len(out) == len(transactions) - 6
    for _, run in truth.groupby(["store_num", "run"]):
        gaps = run.week_end_date.sort_values().diff().dropna().dt.days
        assert (gaps == 7).all()
