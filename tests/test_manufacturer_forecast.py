"""Manufacturer forecast: shipment alignment, baseline and promotion lift on hand-built frames."""

import datetime as dt

import pandas as pd
import pytest

from cpfr.manufacturer import forecast as fc
from cpfr.manufacturer.forecast import (
    HORIZON_WEEKS,
    PROMO_THRESHOLD,
    WINDOW_WEEKS,
    forecast,
)

AS_OF = dt.date(2011, 1, 26)
WEEK = dt.timedelta(days=7)
COLUMNS = ["upc", "week_end_date", "forecast_units", "baseline_units", "lift", "promo_planned"]
FUTURE = [AS_OF + k * WEEK for k in range(1, 14)]


def window_weeks():
    """The 13 sales weeks of the recent window, oldest first."""
    return [AS_OF - (12 - k) * WEEK for k in range(13)]


def ships(proxies, upc=1001):
    """Shipment rows from {sales week: units}; shipment week = sales week + 7 days."""
    rows = [(upc, pd.Timestamp(s + WEEK), int(u // 12 + 1), u) for s, u in proxies.items()]
    return pd.DataFrame(rows, columns=["upc", "week_end_date", "cases", "units"])


def plan(shares, upc=1001):
    """Plan rows from {week: (feature, display, tpr)}."""
    rows = [(upc, pd.Timestamp(w), f, d, t, 0.1) for w, (f, d, t) in shares.items()]
    return pd.DataFrame(
        rows, columns=["upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"]
    )


def no_plan():
    return plan({})


def one(frame, week):
    [row] = frame[pd.to_datetime(frame.week_end_date) == pd.Timestamp(week)].to_dict("records")
    return row


def test_constants():
    assert PROMO_THRESHOLD == 0.5
    assert WINDOW_WEEKS == 13 and HORIZON_WEEKS == 13


def test_thirteen_forecast_weeks_columns_and_types():
    got = forecast(ships({w: 12 for w in window_weeks()}), no_plan(), [1001], AS_OF)
    assert list(got.columns) == COLUMNS
    assert [d.date() for d in pd.to_datetime(got.week_end_date)] == FUTURE
    assert set(got.upc) == {1001}
    assert got.forecast_units.dtype == float and got.baseline_units.dtype == float and got.lift.dtype == float
    assert got.promo_planned.dtype == bool
    assert (got.forecast_units == 12.0).all() and (got.lift == 1.0).all() and not got.promo_planned.any()


def test_hand_computed_baseline_and_lift():
    weeks = window_weeks()
    promo_in_window = {weeks[3]: 30, weeks[8]: 40}
    plain_values = [8, 9, 10, 10, 10, 10, 10, 11, 12, 10, 10]  # median 10
    plain_weeks = [w for w in weeks if w not in promo_in_window]
    proxies = dict(zip(plain_weeks, plain_values)) | promo_in_window
    early_promo = AS_OF - 30 * WEEK  # outside the window but still counts for the lift
    proxies[early_promo] = 50
    shares = {w: (0.6, 0.0, 0.0) for w in [*promo_in_window, early_promo]}
    shares[FUTURE[1]] = (0.0, 0.5, 0.0)  # exactly the threshold -> promotion
    shares[FUTURE[2]] = (0.4999, 0.0, 0.3)  # just below -> not a promotion
    got = forecast(ships(proxies), plan(shares), [1001], AS_OF)
    # lift = median(30/10, 40/10, 50/10) = 4
    assert (got.baseline_units == 10.0).all() and (got.lift == 4.0).all()
    assert one(got, FUTURE[1])["promo_planned"]
    assert one(got, FUTURE[1])["forecast_units"] == 40.0
    assert not one(got, FUTURE[2])["promo_planned"]
    assert one(got, FUTURE[2])["forecast_units"] == 10.0
    assert got.promo_planned.sum() == 1


def test_shipment_of_week_w_is_sales_of_week_w_minus_7():
    # Plan promotion at sales week s0; its sales show up in the shipment of s0 + 7 days.
    s0 = window_weeks()[5]
    proxies = {w: 10 for w in window_weeks()} | {s0: 100}
    got = forecast(ships(proxies), plan({s0: (1.0, 0.0, 0.0), FUTURE[0]: (1.0, 0.0, 0.0)}), [1001], AS_OF)
    assert one(got, FUTURE[0])["lift"] == 10.0
    assert one(got, FUTURE[0])["forecast_units"] == 100.0
    # Same numbers with the promotion one week off: the aligned shipment is plain, so no lift.
    shifted = plan({s0 + WEEK: (1.0, 0.0, 0.0), FUTURE[0]: (1.0, 0.0, 0.0)})
    assert one(forecast(ships(proxies), shifted, [1001], AS_OF), FUTURE[0])["lift"] == 1.0


def test_shipments_after_as_of_plus_7_are_not_used():
    base = {w: 10 for w in window_weeks()}
    later = {AS_OF + WEEK: 900, AS_OF + 2 * WEEK: 900}  # shipments at as_of + 14 and + 21 days
    promo_later = plan({AS_OF + WEEK: (1.0, 0.0, 0.0), FUTURE[0]: (1.0, 0.0, 0.0)})
    got = forecast(ships(base | later), promo_later, [1001], AS_OF)
    expected = forecast(ships(base), promo_later, [1001], AS_OF)
    pd.testing.assert_frame_equal(got, expected)
    assert (got.baseline_units == 10.0).all() and (got.lift == 1.0).all()


def test_shipment_at_as_of_plus_7_is_used():
    # The shipment of as_of + 7 days is the sales proxy of the as-of week itself.
    got = forecast(ships({AS_OF: 36}), no_plan(), [1001], AS_OF)
    assert (got.baseline_units == 36.0).all()


def test_sales_weeks_outside_window_do_not_enter_baseline():
    old = {AS_OF - k * WEEK: 1000 for k in range(13, 40)}
    got = forecast(ships(old | {w: 10 for w in window_weeks()}), no_plan(), [1001], AS_OF)
    assert (got.baseline_units == 10.0).all()


def test_window_start_is_inclusive_at_minus_84_days():
    inside = forecast(ships({AS_OF - 84 * dt.timedelta(days=1): 7, AS_OF - 13 * WEEK: 1000}), no_plan(), [1001], AS_OF)
    assert (inside.baseline_units == 7.0).all()
    outside = forecast(ships({AS_OF - 13 * WEEK: 1000}), no_plan(), [1001], AS_OF)
    assert outside.empty and list(outside.columns) == COLUMNS


def test_even_count_median_is_mean_of_middle_two():
    weeks = window_weeks()
    got = forecast(ships({weeks[0]: 10, weeks[1]: 20}), no_plan(), [1001], AS_OF)
    assert (got.baseline_units == 15.0).all()


def test_no_promotion_weeks_means_lift_one():
    got = forecast(ships({w: 10 + i for i, w in enumerate(window_weeks())}), plan({FUTURE[0]: (1.0, 1.0, 1.0)}), [1001], AS_OF)
    assert (got.lift == 1.0).all()
    assert one(got, FUTURE[0])["promo_planned"] and one(got, FUTURE[0])["forecast_units"] == 16.0


def test_zero_baseline_means_lift_one():
    weeks = window_weeks()
    proxies = {w: 0 for w in weeks} | {weeks[4]: 50}
    got = forecast(ships(proxies), plan({weeks[4]: (1.0, 0, 0), FUTURE[0]: (1.0, 0, 0)}), [1001], AS_OF)
    assert (got.baseline_units == 0.0).all() and (got.lift == 1.0).all()
    assert (got.forecast_units == 0.0).all()


def test_fallback_when_every_window_week_is_promotion():
    weeks = window_weeks()
    proxies = {weeks[0]: 10, weeks[1]: 20, weeks[2]: 30, AS_OF - 20 * WEEK: 90}
    shares = {w: (0.0, 0.0, 0.9) for w in proxies} | {FUTURE[3]: (0.0, 0.0, 0.9)}
    got = forecast(ships(proxies), plan(shares), [1001], AS_OF)
    # baseline = median(10, 20, 30) over the whole window; lift = median(.5, 1, 1.5, 4.5) = 1.25
    assert (got.baseline_units == 20.0).all() and (got.lift == 1.25).all()
    assert one(got, FUTURE[3])["forecast_units"] == 25.0


def test_upc_without_window_proxy_has_no_rows_and_other_upcs_are_independent():
    a = ships({w: 10 for w in window_weeks()}, upc=1001)
    b = ships({AS_OF - 30 * WEEK: 99}, upc=1002)
    c = ships({w: 24 for w in window_weeks()}, upc=1003)
    frame = pd.concat([c, b, a], ignore_index=True)
    got = forecast(frame, no_plan(), [1003, 1002, 1001], AS_OF)
    assert sorted(set(got.upc)) == [1001, 1003]
    assert len(got) == 26
    assert list(zip(got.upc, got.week_end_date)) == sorted(zip(got.upc, got.week_end_date))
    only = forecast(frame, no_plan(), [1003], AS_OF)
    pd.testing.assert_frame_equal(only, got[got.upc == 1003].reset_index(drop=True))


def test_upcs_not_listed_are_ignored():
    frame = pd.concat([ships({AS_OF: 10}, upc=1001), ships({AS_OF: 20}, upc=1002)], ignore_index=True)
    assert set(forecast(frame, no_plan(), [1002], AS_OF).upc) == {1002}


def test_same_input_same_output_regardless_of_row_order():
    weeks = window_weeks()
    proxies = {w: 10 + (i % 3) for i, w in enumerate(weeks)}
    shares = {weeks[2]: (0.7, 0, 0), FUTURE[4]: (0.7, 0, 0)}
    s, p = ships(proxies), plan(shares)
    first = forecast(s, p, [1001], AS_OF)
    again = forecast(s.iloc[::-1].reset_index(drop=True), p.iloc[::-1].reset_index(drop=True), [1001], AS_OF)
    pd.testing.assert_frame_equal(first, again)


def test_accepts_timestamp_or_date_as_of():
    s = ships({w: 10 for w in window_weeks()})
    pd.testing.assert_frame_equal(forecast(s, no_plan(), [1001], AS_OF), forecast(s, no_plan(), [1001], pd.Timestamp(AS_OF)))


@pytest.mark.parametrize("name", ["cpfr.retailer", "data/retailer", "data/raw"])
def test_module_has_no_forbidden_reference(name):
    import inspect

    assert name not in inspect.getsource(fc)
