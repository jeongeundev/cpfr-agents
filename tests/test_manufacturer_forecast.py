"""Manufacturer forecast: shipment alignment, baseline and promotion lift on hand-built frames."""

import datetime as dt

import pandas as pd
import pytest

from cpfr.evaluation import tune
from cpfr.manufacturer import forecast as fc
from cpfr.manufacturer.forecast import (
    BASELINE_WEEKS,
    HORIZON_WEEKS,
    PROMO_THRESHOLD,
    WINDOW_WEEKS,
    forecast,
)

AS_OF = dt.date(2011, 1, 26)
WEEK = dt.timedelta(days=7)
COLUMNS = ["upc", "week_end_date", "forecast_units", "baseline_units", "lift", "promo_planned"]
FUTURE = [AS_OF + k * WEEK for k in range(1, 14)]
MODULE_SWITCHES = (fc.LIFT_BASE, fc.POST_PROMO, fc.LEVEL_WEIGHT)  # read before any test pins them
MODULE_LIFT_KINDS = fc.LIFT_KINDS
MODULE_LIFT_SWITCHES = (fc.LIFT_MODEL, fc.LIFT_INTERCEPT, fc.LIFT_MIN_WEEKS_PER_COEF, fc.LIFT_SHARE_STEP)
MODULE_FIT_SWITCHES = (fc.LIFT_PRICE, fc.LIFT_SMEAR, fc.LIFT_HALF_LIFE_WEEKS)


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


def pin(monkeypatch, lift_base="current", post_promo=False, level_weight=0.0):
    """Set the three switch constants; the defaults are the model of decision 0009."""
    monkeypatch.setattr(fc, "LIFT_BASE", lift_base)
    monkeypatch.setattr(fc, "POST_PROMO", post_promo)
    monkeypatch.setattr(fc, "LEVEL_WEIGHT", level_weight)


@pytest.fixture(autouse=True)
def current_model(monkeypatch):
    """Hand-computed numbers below assume the 0009 model unless a test switches a constant itself."""
    pin(monkeypatch)
    monkeypatch.setattr(fc, "LIFT_KINDS", "two")
    monkeypatch.setattr(fc, "LIFT_MODEL", "kinds")
    fit_switch(monkeypatch)


def fit_switch(monkeypatch, price="regression", smear=False, half_life=None):
    """Set LIFT_PRICE, LIFT_SMEAR and LIFT_HALF_LIFE_WEEKS; the defaults are the model of decision 0016."""
    monkeypatch.setattr(fc, "LIFT_PRICE", price)
    monkeypatch.setattr(fc, "LIFT_SMEAR", smear)
    monkeypatch.setattr(fc, "LIFT_HALF_LIFE_WEEKS", half_life)


def one(frame, week):
    [row] = frame[pd.to_datetime(frame.week_end_date) == pd.Timestamp(week)].to_dict("records")
    return row


def test_constants():
    assert PROMO_THRESHOLD == 0.5
    assert WINDOW_WEEKS == 13 and HORIZON_WEEKS == 13
    assert BASELINE_WEEKS == 13  # fixed; chosen on the dev origins in decision 0009
    assert MODULE_SWITCHES == ("per_week", False, 0.25)  # fixed; chosen on the dev origins in decision 0013
    assert MODULE_LIFT_KINDS == "four_pooled"  # fixed; chosen on the dev origins in decision 0015
    switches = {"LIFT_PRICE": fc.LIFT_PRICE, "LIFT_SMEAR": fc.LIFT_SMEAR, "LIFT_HALF_LIFE_WEEKS": fc.LIFT_HALF_LIFE_WEEKS}
    assert switches in [swap for _, swap in tune.CANDIDATES]  # a candidate of the tune command


def test_switch_constants_are_in_range():
    lift_base, post_promo, level_weight = MODULE_SWITCHES
    assert lift_base in ("current", "per_week")
    assert isinstance(post_promo, bool)
    assert isinstance(level_weight, float) and 0.0 <= level_weight <= 1.0


def assert_product_rule(frame):
    """Every row's forecast is the baseline times the multiplier applied that week."""
    assert (frame.forecast_units == frame.baseline_units * frame.lift).all()
    assert (frame.lift[~frame.promo_planned] == 1.0).all()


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
    # lift = median(30/10, 40/10, 50/10) = 4, applied only on the planned week
    assert (got.baseline_units == 10.0).all() and one(got, FUTURE[1])["lift"] == 4.0
    assert_product_rule(got)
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
    assert (got.baseline_units == 20.0).all() and one(got, FUTURE[3])["lift"] == 1.25
    assert_product_rule(got)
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


def kind_history():
    """Plain proxies 10 in the window (baseline 10), strong history lift 4, price history lift 2."""
    weeks = window_weeks()
    strong = {weeks[1]: 30, weeks[9]: 40, AS_OF - 30 * WEEK: 50}  # ratios 3, 4, 5 -> 4
    price = {weeks[4]: 15, AS_OF - 40 * WEEK: 25}  # ratios 1.5, 2.5 -> 2
    proxies = {w: 10 for w in weeks} | strong | price
    shares = {w: (1.0, 0.0, 0.0) for w in strong} | {w: (0.0, 0.0, 0.8) for w in price}
    return proxies, shares


def test_per_kind_lifts_and_kind_boundaries():
    proxies, shares = kind_history()
    shares |= {
        FUTURE[0]: (0.5, 0.0, 0.0),  # feature exactly the threshold -> strong
        FUTURE[1]: (0.0, 0.49, 0.6),  # display below, tpr above -> price
        FUTURE[2]: (0.3, 0.5, 0.9),  # display at the threshold -> strong despite a larger tpr
        FUTURE[3]: (0.0, 0.0, 0.5),  # tpr exactly the threshold -> price
        FUTURE[4]: (0.49, 0.49, 0.49),  # below everywhere -> none
    }
    got = forecast(ships(proxies), plan(shares), [1001], AS_OF)
    assert (got.baseline_units == 10.0).all()
    expected = {0: (4.0, True), 1: (2.0, True), 2: (4.0, True), 3: (2.0, True), 4: (1.0, False)}
    for k, (lift, planned) in expected.items():
        row = one(got, FUTURE[k])
        assert (row["lift"], row["promo_planned"], row["forecast_units"]) == (lift, planned, 10.0 * lift)
    assert got.promo_planned.sum() == 4
    assert_product_rule(got)


def test_display_share_alone_is_strong():
    proxies, shares = kind_history()
    got = forecast(ships(proxies), plan(shares | {FUTURE[0]: (0.0, 0.7, 0.0)}), [1001], AS_OF)
    assert one(got, FUTURE[0])["lift"] == 4.0


def test_kind_absent_from_history_uses_combined_lift():
    weeks = window_weeks()
    strong_only = {weeks[2]: 30, weeks[7]: 50}  # ratios 3, 5 -> 4
    proxies = {w: 10 for w in weeks} | strong_only
    shares = {w: (0.0, 0.9, 0.0) for w in strong_only} | {FUTURE[0]: (0.0, 0.0, 0.9), FUTURE[1]: (0.9, 0, 0)}
    got = forecast(ships(proxies), plan(shares), [1001], AS_OF)
    assert one(got, FUTURE[0])["lift"] == 4.0 and one(got, FUTURE[0])["forecast_units"] == 40.0
    assert one(got, FUTURE[1])["lift"] == 4.0
    # Price-only history: a strong-planned week falls back to the combined (= price) lift.
    price_only = {weeks[2]: 20, weeks[7]: 20, AS_OF - 20 * WEEK: 50}  # ratios 2, 2, 5 -> 2
    proxies = {w: 10 for w in weeks} | price_only
    shares = {w: (0.0, 0.0, 0.9) for w in price_only} | {FUTURE[0]: (1.0, 0.0, 0.0)}
    got = forecast(ships(proxies), plan(shares), [1001], AS_OF)
    assert one(got, FUTURE[0])["lift"] == 2.0
    assert_product_rule(got)


def test_no_promotion_history_or_zero_baseline_gives_lift_one_for_both_kinds():
    weeks = window_weeks()
    future = {FUTURE[0]: (1.0, 0.0, 0.0), FUTURE[1]: (0.0, 0.0, 1.0)}
    none = forecast(ships({w: 10 for w in weeks}), plan(future), [1001], AS_OF)
    assert (none.lift == 1.0).all() and (none.forecast_units == 10.0).all()
    assert none.promo_planned.sum() == 2
    zero = {w: 0 for w in weeks} | {weeks[3]: 50, weeks[5]: 70}
    shares = {weeks[3]: (1.0, 0, 0), weeks[5]: (0, 0, 1.0)} | future
    got = forecast(ships(zero), plan(shares), [1001], AS_OF)
    assert (got.baseline_units == 0.0).all() and (got.lift == 1.0).all()
    assert_product_rule(got)


def recent_history():
    """Window proxies k+1 at weeks[k]; weeks[10] has no proxy; weeks[11] is a strong week of 100."""
    weeks = window_weeks()
    proxies = {w: k + 1 for k, w in enumerate(weeks) if k != 10} | {weeks[11]: 100}
    shares = {weeks[11]: (1.0, 0.0, 0.0), FUTURE[0]: (1.0, 0.0, 0.0)}
    return ships(proxies), plan(shares)


def test_baseline_uses_most_recent_n_plain_weeks(monkeypatch):
    s, p = recent_history()
    # Plain weeks with a proxy, newest first: 13, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1 (11 weeks).
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 3)
    got = forecast(s, p, [1001], AS_OF)
    assert (got.baseline_units == 10.0).all()  # median(13, 10, 9)
    assert one(got, FUTURE[0])["lift"] == 10.0 and one(got, FUTURE[0])["forecast_units"] == 100.0
    assert_product_rule(got)
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 5)
    assert (forecast(s, p, [1001], AS_OF).baseline_units == 9.0).all()  # median(13, 10, 9, 8, 7)
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 4)
    assert (forecast(s, p, [1001], AS_OF).baseline_units == 9.5).all()  # median(13, 10, 9, 8)


def test_fewer_plain_weeks_than_n_uses_all_of_them(monkeypatch):
    s, p = recent_history()
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 13)
    got = forecast(s, p, [1001], AS_OF)
    assert (got.baseline_units == 6.0).all()  # median of 1..10 and 13
    assert one(got, FUTURE[0])["lift"] == 100.0 / 6.0
    assert_product_rule(got)


def test_monkeypatched_baseline_weeks_changes_output(monkeypatch):
    s, p = recent_history()
    before = forecast(s, p, [1001], AS_OF)
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 3)
    after = forecast(s, p, [1001], AS_OF)
    assert not before.baseline_units.equals(after.baseline_units)


def test_no_plain_weeks_falls_back_to_all_window_weeks_for_any_n(monkeypatch):
    weeks = window_weeks()
    proxies = {weeks[0]: 10, weeks[1]: 20, weeks[2]: 30, weeks[3]: 40}
    shares = {weeks[0]: (1.0, 0, 0), weeks[1]: (0, 0, 1.0), weeks[2]: (0, 1.0, 0), weeks[3]: (0, 0, 0.6)}
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 3)
    got = forecast(ships(proxies), plan(shares), [1001], AS_OF)
    assert (got.baseline_units == 25.0).all()


@pytest.mark.parametrize("name", ["cpfr.retailer", "data/retailer", "data/raw"])
def test_module_has_no_forbidden_reference(name):
    import inspect

    assert name not in inspect.getsource(fc)


# --- switches: level blend, per-week lift base, post-promotion factor -----------------------------


def ago(k):
    """The sales week k weeks before the as-of week."""
    return AS_OF - k * WEEK


def assert_product(frame):
    assert (frame.forecast_units == frame.baseline_units * frame.lift).all()


def test_level_blend_of_median_and_latest_level_week(monkeypatch):
    # M = median(10 x 12, 20) = 10; L = the as-of week (20). The previous week has a plan row below
    # the threshold, which is not a promotion, so the as-of week is still a level week.
    s = ships({ago(k): 10 for k in range(1, 13)} | {ago(0): 20})
    p = plan({ago(1): (0.0, 0.0, 0.3)})
    for weight, expected in ((0.0, 10.0), (0.25, 12.5), (0.5, 15.0), (1.0, 20.0)):
        pin(monkeypatch, level_weight=weight)
        got = forecast(s, p, [1001], AS_OF)
        assert (got.baseline_units == expected).all() and (got.lift == 1.0).all()
        assert_product(got)


def test_level_week_skips_a_post_promotion_week(monkeypatch):
    # ago(1) is strong, so ago(0) (30) is a post-promotion week: L = ago(2) (16).
    # M = median(30, 16, 10 x 10) = 10.
    s = ships({ago(0): 30, ago(1): 50, ago(2): 16} | {ago(k): 10 for k in range(3, 13)})
    p = plan({ago(1): (1.0, 0.0, 0.0)})
    pin(monkeypatch, level_weight=0.5)
    assert (forecast(s, p, [1001], AS_OF).baseline_units == 13.0).all()
    pin(monkeypatch, level_weight=1.0)
    assert (forecast(s, p, [1001], AS_OF).baseline_units == 16.0).all()


def test_no_level_week_means_median_only(monkeypatch):
    pin(monkeypatch, level_weight=1.0)
    # Every plain week follows a promotion: M = median(12, 14) = 13, no L.
    s = ships({ago(3): 40, ago(2): 12, ago(1): 40, ago(0): 14})
    p = plan({ago(3): (1.0, 0, 0), ago(1): (0, 0, 1.0)})
    assert (forecast(s, p, [1001], AS_OF).baseline_units == 13.0).all()
    # Every window week is a promotion: M = median of the whole window = 20, no L.
    s = ships({ago(0): 10, ago(1): 20, ago(2): 30})
    p = plan({ago(k): (0, 0, 0.9) for k in range(3)})
    assert (forecast(s, p, [1001], AS_OF).baseline_units == 20.0).all()


def level_shift_history(post_value=10):
    """Plain 10 in the last 14 weeks (strong 40 at ago(5)), plain 20 before (strong 60 at ago(15)).

    Current baseline 10. Baseline at ago(6): median(10 x 8, 20 x 4) = 10; at ago(16): 20.
    ago(4) and ago(14) are the post-promotion weeks.
    """
    proxies = {ago(k): 10 for k in range(14)} | {ago(k): 20 for k in range(14, 26)}
    proxies |= {ago(5): 40, ago(15): 60, ago(4): post_value}
    shares = {ago(5): (1.0, 0, 0), ago(15): (1.0, 0, 0), FUTURE[0]: (1.0, 0, 0), FUTURE[2]: (0, 0, 0.9)}
    return ships(proxies), plan(shares)


def test_per_week_lift_divides_by_the_baseline_of_that_week(monkeypatch):
    s, p = level_shift_history()
    got = forecast(s, p, [1001], AS_OF)  # current: median(40/10, 60/10) = 5
    assert one(got, FUTURE[0])["lift"] == 5.0 and one(got, FUTURE[2])["lift"] == 5.0
    pin(monkeypatch, lift_base="per_week")
    got = forecast(s, p, [1001], AS_OF)  # median(40/10, 60/20) = 3.5; price falls back to combined
    assert (got.baseline_units == 10.0).all()
    assert (one(got, FUTURE[0])["lift"], one(got, FUTURE[0])["forecast_units"]) == (3.5, 35.0)
    assert one(got, FUTURE[2])["lift"] == 3.5
    assert (got.lift[~got.promo_planned] == 1.0).all()
    assert_product(got)


def test_per_week_skips_weeks_without_an_earlier_baseline(monkeypatch):
    pin(monkeypatch, lift_base="per_week")
    # ago(20) strong has no proxy in its own window (ago(33)..ago(21)): skipped.
    # ago(5) price: 20 / 10 = 2 -> strong falls back to the combined 2.
    base = {ago(k): 10 for k in range(13)}
    s = ships(base | {ago(5): 20, ago(20): 60})
    p = plan({ago(5): (0, 0, 1.0), ago(20): (1.0, 0, 0), FUTURE[0]: (1.0, 0, 0), FUTURE[1]: (0, 0, 1.0)})
    got = forecast(s, p, [1001], AS_OF)
    assert (one(got, FUTURE[0])["lift"], one(got, FUTURE[1])["lift"]) == (2.0, 2.0)
    pin(monkeypatch, lift_base="current")
    got = forecast(s, p, [1001], AS_OF)
    assert (one(got, FUTURE[0])["lift"], one(got, FUTURE[1])["lift"]) == (6.0, 2.0)
    # Every promotion week skipped -> lift 1.
    pin(monkeypatch, lift_base="per_week")
    got = forecast(ships(base | {ago(20): 60}), plan({ago(20): (1.0, 0, 0), FUTURE[0]: (1.0, 0, 0)}), [1001], AS_OF)
    assert (got.lift == 1.0).all()


def test_per_week_lift_with_a_zero_current_baseline_still_forecasts_zero(monkeypatch):
    pin(monkeypatch, lift_base="per_week")
    # Baseline at ago(21) = 10, so the strong lift is 60 / 10 = 6, but the current baseline is 0.
    proxies = {ago(k): 0 for k in range(13)} | {ago(k): 10 for k in range(21, 26)} | {ago(20): 60}
    got = forecast(ships(proxies), plan({ago(20): (1.0, 0, 0), FUTURE[0]: (1.0, 0, 0)}), [1001], AS_OF)
    assert one(got, FUTURE[0])["lift"] == 6.0
    assert (got.baseline_units == 0.0).all() and (got.forecast_units == 0.0).all()


def post_history(upc=1001):
    """Plain 8; strong 40 at ago(6) and ago(10); post-promotion weeks ago(5) = 12 and ago(9) = 10.

    Baseline median(8 x 9, 10, 12) = 8, strong lift 5, post-promotion ratios 1.5 and 1.25 -> 1.375.
    """
    proxies = {ago(k): 8 for k in range(13)} | {ago(6): 40, ago(10): 40, ago(5): 12, ago(9): 10}
    return ships(proxies, upc), {ago(6): (1.0, 0, 0), ago(10): (1.0, 0, 0)}


def test_post_promotion_factor_per_upc(monkeypatch):
    s, shares = post_history()
    p = plan(shares | {FUTURE[0]: (1.0, 0, 0)})
    got = forecast(s, p, [1001], AS_OF)
    assert one(got, FUTURE[1])["lift"] == 1.0  # POST_PROMO off: a week without a promotion has lift 1
    pin(monkeypatch, post_promo=True)
    got = forecast(s, p, [1001], AS_OF)
    assert (got.baseline_units == 8.0).all()
    assert (one(got, FUTURE[0])["lift"], one(got, FUTURE[0])["forecast_units"]) == (5.0, 40.0)
    row = one(got, FUTURE[1])
    assert (row["lift"], row["forecast_units"], row["promo_planned"]) == (1.375, 11.0, False)
    assert (got.lift[got.week_end_date > pd.Timestamp(FUTURE[1])] == 1.0).all()
    assert_product(got)


def test_post_promotion_factor_on_the_week_after_a_promoted_as_of_week(monkeypatch):
    pin(monkeypatch, post_promo=True)
    _, shares = post_history()
    s = ships({ago(k): 8 for k in range(1, 13)} | {ago(6): 40, ago(10): 40, ago(5): 12, ago(9): 10, ago(0): 40})
    got = forecast(s, plan(shares | {ago(0): (1.0, 0, 0)}), [1001], AS_OF)
    row = one(got, FUTURE[0])
    assert (row["baseline_units"], row["lift"], row["forecast_units"], row["promo_planned"]) == (8.0, 1.375, 11.0, False)
    assert_product(got)


def pooled_inputs():
    """1001 (post ratios 1.5, 1.25), 1002 (flat 20, no post-promotion history), 1003 (post ratio 2).

    1003: plain 10 except strong 30 at ago(3) and post-promotion 20 at ago(2); baseline 10.
    1002 is strong in the first forecast week, so the second one is a post-promotion week.
    """
    s1, shares1 = post_history(1001)
    s2 = ships({ago(k): 20 for k in range(13)}, upc=1002)
    s3 = ships({ago(k): 10 for k in range(13)} | {ago(3): 30, ago(2): 20}, upc=1003)
    p = pd.concat(
        [plan(shares1, 1001), plan({FUTURE[0]: (1.0, 0, 0)}, 1002), plan({ago(3): (1.0, 0, 0)}, 1003)],
        ignore_index=True,
    )
    return pd.concat([s1, s2, s3], ignore_index=True), p


def test_post_promotion_factor_falls_back_to_all_shipment_upcs_whatever_upcs_asked(monkeypatch):
    pin(monkeypatch, post_promo=True)
    s, p = pooled_inputs()
    alone = forecast(s, p, [1002], AS_OF)
    row = one(alone, FUTURE[1])
    assert (row["lift"], row["forecast_units"]) == (1.5, 30.0)  # median(1.5, 1.25, 2)
    everything = forecast(s, p, [1001, 1002, 1003], AS_OF)
    pd.testing.assert_frame_equal(alone, everything[everything.upc == 1002].reset_index(drop=True))
    assert_product(everything)
    # Only 1002 in the input: no post-promotion week anywhere -> 1.
    only = forecast(s[s.upc == 1002], p, [1002], AS_OF)
    assert one(only, FUTURE[1])["lift"] == 1.0


def test_post_promotion_factor_with_per_week_base(monkeypatch):
    s, p = level_shift_history(post_value=12)
    p = pd.concat([p, plan({FUTURE[1]: (0, 0, 0)})], ignore_index=True)  # a plan row of kind none
    pin(monkeypatch, post_promo=True)
    # current: median(12/10, 20/10) = 1.6
    assert one(forecast(s, p, [1001], AS_OF), FUTURE[1])["lift"] == pytest.approx(1.6)
    pin(monkeypatch, lift_base="per_week", post_promo=True)
    # ago(4): 12 / baseline at ago(5) (10); ago(14): 20 / baseline at ago(15) (20) -> median(1.2, 1) = 1.1
    got = forecast(s, p, [1001], AS_OF)
    row = one(got, FUTURE[1])
    assert row["lift"] == pytest.approx(1.1) and not row["promo_planned"]  # promo_planned: strong or price only
    assert_product(got)


def test_post_promotion_weeks_without_a_base_fall_back_to_the_pool(monkeypatch):
    pin(monkeypatch, lift_base="per_week", post_promo=True)
    s, p = pooled_inputs()
    # 1002 gets an old post-promotion week ago(19) whose base week ago(20) (planned, no proxy) has no
    # baseline: skipped, so 1002 still uses the pool. 1001: 12/8, 10/8 (bases at ago(6), ago(10) are 8);
    # 1003: 20 / baseline at ago(3) (10) = 2.
    s = pd.concat([s, ships({ago(19): 99}, upc=1002)], ignore_index=True)
    p = pd.concat([p, plan({ago(20): (1.0, 0, 0)}, 1002)], ignore_index=True)
    assert one(forecast(s, p, [1002], AS_OF), FUTURE[1])["lift"] == 1.5


def test_all_switches_ignore_shipments_after_as_of_plus_7(monkeypatch):
    pin(monkeypatch, lift_base="per_week", post_promo=True, level_weight=0.5)
    s, p = pooled_inputs()
    later = pd.concat(
        [ships({AS_OF + WEEK: 900, AS_OF + 2 * WEEK: 900}, upc=u) for u in (1001, 1002, 1003)], ignore_index=True
    )
    got = forecast(pd.concat([s, later], ignore_index=True), p, [1001, 1002, 1003], AS_OF)
    pd.testing.assert_frame_equal(got, forecast(s, p, [1001, 1002, 1003], AS_OF))
    assert_product(got)


# --- LIFT_KINDS: promotion sub-kinds (both, display, feature, price) --------------------------------

MODES = ("two", "four", "four_pooled")


def run_mode(monkeypatch, mode, s, p, upcs=(1001,)):
    monkeypatch.setattr(fc, "LIFT_KINDS", mode)
    got = forecast(s, p, list(upcs), AS_OF)
    assert_product_rule(got)
    return got


def lifts_at(frame, weeks, upc=1001):
    own = frame[frame.upc == upc]
    return [one(own, w)["lift"] for w in weeks]


def sub_kind_history():
    """Plain 10 (baseline 10); one week each of feature 2, display 3, both 4 and price 1.5 (ratios)."""
    proxies = {ago(k): 10 for k in range(13)} | {ago(2): 20, ago(4): 30, ago(6): 40, ago(8): 15}
    shares = {ago(2): (1.0, 0, 0), ago(4): (0, 1.0, 0), ago(6): (1.0, 1.0, 0), ago(8): (0, 0, 1.0)}
    return proxies, shares


def test_sub_kind_boundaries_and_single_week_kinds(monkeypatch):
    proxies, shares = sub_kind_history()
    future = [
        (0.5, 0.0, 0.0),  # feature exactly at the threshold -> feature
        (0.0, 0.5, 0.0),  # display exactly at the threshold -> display
        (0.5, 0.5, 0.0),  # both exactly at the threshold -> both
        (0.6, 0.49, 0.9),  # display just below -> feature despite a larger tpr
        (0.49, 0.6, 0.0),  # feature just below -> display
        (0.49, 0.49, 0.5),  # tpr only -> price
        (0.49, 0.49, 0.49),  # nothing -> not a promotion
    ]
    p = plan(shares | dict(zip(FUTURE, future)))
    weeks = FUTURE[:7]
    two = run_mode(monkeypatch, "two", ships(proxies), p)
    assert lifts_at(two, weeks) == [3.0, 3.0, 3.0, 3.0, 3.0, 1.5, 1.0]  # strong = median(2, 3, 4)
    for mode in ("four", "four_pooled"):
        got = run_mode(monkeypatch, mode, ships(proxies), p)
        assert lifts_at(got, weeks) == [2.0, 3.0, 4.0, 2.0, 3.0, 1.5, 1.0]
        assert (got.forecast_units == got.baseline_units * got.lift).all()
        pd.testing.assert_series_equal(got.baseline_units, two.baseline_units)
        pd.testing.assert_series_equal(got.promo_planned, two.promo_planned)
    assert two.promo_planned.tolist() == [True] * 6 + [False] * 7


def test_four_falls_back_kind_then_strong_then_all_then_one(monkeypatch):
    week = {"feature": (1.0, 0, 0), "display": (0, 1.0, 0), "both": (1.0, 1.0, 0), "price": (0, 0, 1.0)}
    future = dict(zip(FUTURE, [week["feature"], week["display"], week["both"], week["price"]]))
    weeks = FUTURE[:4]
    # feature 2 and display 4 (strong 3), price 1.5 and 2.5 (all promoted weeks: 2.25).
    proxies = {ago(k): 10 for k in range(13)} | {ago(2): 20, ago(4): 40, ago(6): 15, ago(8): 25}
    shares = {ago(2): week["feature"], ago(4): week["display"], ago(6): week["price"], ago(8): week["price"]}
    got = run_mode(monkeypatch, "four", ships(proxies), plan(shares | future))
    assert lifts_at(got, weeks) == [2.0, 4.0, 3.0, 2.0]  # both -> strong combined
    two = run_mode(monkeypatch, "two", ships(proxies), plan(shares | future))
    assert lifts_at(two, weeks) == [3.0, 3.0, 3.0, 2.0]
    # Price-only history: a strong kind has no strong week -> every promoted week (median 2).
    price_only = {ago(k): 10 for k in range(13)} | {ago(6): 15, ago(8): 25}
    price_shares = {ago(6): week["price"], ago(8): week["price"]}
    got = run_mode(monkeypatch, "four", ships(price_only), plan(price_shares | future))
    assert lifts_at(got, weeks) == [2.0, 2.0, 2.0, 2.0]
    # Strong-only history: feature 2, display 4 and 9. both -> strong median(2, 4, 9) = 4; price skips
    # the strong step to every promoted week, which is the same set here (4).
    strong_only = {ago(k): 10 for k in range(13)} | {ago(2): 20, ago(4): 40, ago(6): 90}
    strong_shares = {ago(2): week["feature"], ago(4): week["display"], ago(6): week["display"]}
    got = run_mode(monkeypatch, "four", ships(strong_only), plan(strong_shares | future))
    assert lifts_at(got, weeks) == [2.0, 6.5, 4.0, 4.0]
    # No promotion history -> 1; a zero current baseline (LIFT_BASE current) skips every ratio -> 1.
    got = run_mode(monkeypatch, "four", ships({ago(k): 10 for k in range(13)}), plan(future))
    assert lifts_at(got, weeks) == [1.0] * 4
    zero = {ago(k): 0 for k in range(13)} | {ago(2): 20, ago(6): 15}
    got = run_mode(monkeypatch, "four", ships(zero), plan({ago(2): week["feature"], ago(6): week["price"]} | future))
    assert lifts_at(got, weeks) == [1.0] * 4 and (got.forecast_units == 0.0).all()


def pooled_kind_inputs():
    """Display ratios by UPC (current base 10): 1001 -> 2, 2, 2; 1003 -> 3, 4 (pooled by week: 2).

    The median of the per-UPC medians would be median(2, 3.5) = 2.75. 1002 has one feature week of
    ratio 5 only. 1004 has no promotion history. 1005 has a zero baseline and a display week (skipped).
    Every UPC plans display in FUTURE[0], both in FUTURE[1] and price in FUTURE[2].
    """
    flat = {ago(k): 10 for k in range(13)}
    history = {
        1001: (flat | {ago(2): 20, ago(4): 20, ago(6): 20}, {ago(2): (0, 1.0, 0), ago(4): (0, 1.0, 0), ago(6): (0, 1.0, 0)}),
        1002: (flat | {ago(3): 50}, {ago(3): (1.0, 0, 0)}),
        1003: (flat | {ago(5): 30, ago(7): 40}, {ago(5): (0, 0.8, 0), ago(7): (0.2, 0.9, 0.0)}),
        1004: (flat, {}),
        1005: ({ago(k): 0 for k in range(13)} | {ago(2): 50}, {ago(2): (0, 1.0, 0)}),
    }
    future = {FUTURE[0]: (0, 1.0, 0), FUTURE[1]: (1.0, 1.0, 0), FUTURE[2]: (0, 0, 1.0)}
    s = pd.concat([ships(proxies, u) for u, (proxies, _) in history.items()], ignore_index=True)
    p = pd.concat([plan(shares | future, u) for u, (_, shares) in history.items()], ignore_index=True)
    return s, p


def test_four_pooled_inserts_the_week_pooled_median_after_the_own_kind(monkeypatch):
    s, p = pooled_kind_inputs()
    upcs = (1001, 1002, 1003, 1004, 1005)
    weeks = FUTURE[:3]
    four = run_mode(monkeypatch, "four", s, p, upcs)
    pooled = run_mode(monkeypatch, "four_pooled", s, p, upcs)
    expected_four = {1001: [2, 2, 2], 1002: [5, 5, 5], 1003: [3.5, 3.5, 3.5], 1004: [1, 1, 1], 1005: [1, 1, 1]}
    # display: own kind first (1001, 1003), else the pool of display weeks (2, not 2.75); both and
    # price exist nowhere, so they continue as in "four".
    expected_pooled = {1001: [2, 2, 2], 1002: [2, 5, 5], 1003: [3.5, 3.5, 3.5], 1004: [2, 1, 1], 1005: [2, 1, 1]}
    for upc in upcs:
        assert lifts_at(four, weeks, upc) == expected_four[upc]
        assert lifts_at(pooled, weeks, upc) == expected_pooled[upc]
    assert (pooled[pooled.upc == 1005].forecast_units == 0.0).all()
    for mode in MODES:
        got = run_mode(monkeypatch, mode, s, p, upcs)
        pd.testing.assert_series_equal(got.baseline_units, four.baseline_units)
        pd.testing.assert_series_equal(got.promo_planned, four.promo_planned)
        assert (got.lift[~got.promo_planned] == 1.0).all()


def test_four_pooled_reads_every_shipment_upc_whatever_upcs_asked(monkeypatch):
    s, p = pooled_kind_inputs()
    alone = run_mode(monkeypatch, "four_pooled", s, p, [1004])
    everything = run_mode(monkeypatch, "four_pooled", s, p, [1001, 1002, 1003, 1004, 1005])
    pd.testing.assert_frame_equal(alone, everything[everything.upc == 1004].reset_index(drop=True))
    assert one(alone, FUTURE[0])["lift"] == 2.0
    # Without the other UPCs in `shipments` there is nothing to pool.
    only = run_mode(monkeypatch, "four_pooled", s[s.upc == 1004], p, [1004])
    assert one(only, FUTURE[0])["lift"] == 1.0
    # Shipments after as-of + 7 days enter neither the per-kind ratios nor the pool.
    later = pd.concat([ships({AS_OF + WEEK: 900}, upc=u) for u in (1001, 1003, 1004)], ignore_index=True)
    p_later = pd.concat([p, *(plan({AS_OF + WEEK: (0, 1.0, 0)}, u) for u in (1001, 1003))], ignore_index=True)
    got = run_mode(monkeypatch, "four_pooled", pd.concat([s, later], ignore_index=True), p_later, [1004])
    pd.testing.assert_frame_equal(got, alone)


def test_lift_kinds_with_per_week_base_and_other_switches_keep_baselines(monkeypatch):
    pin(monkeypatch, lift_base="per_week", post_promo=True, level_weight=0.5)
    s, p = pooled_kind_inputs()
    upcs = (1001, 1002, 1003, 1004, 1005)
    frames = {mode: run_mode(monkeypatch, mode, s, p, upcs) for mode in MODES}
    for got in frames.values():
        pd.testing.assert_series_equal(got.baseline_units, frames["two"].baseline_units)
        pd.testing.assert_series_equal(got.promo_planned, frames["two"].promo_planned)
        not_promo = ~got.promo_planned
        pd.testing.assert_series_equal(got.lift[not_promo], frames["two"].lift[not_promo])
    assert not frames["two"].lift.equals(frames["four_pooled"].lift)  # read at call time


# --- LIFT_MODEL: continuous lift fitted on the plan values -----------------------------------------

REGRESSIONS = ("display", "display_feature", "display_feature_discount")
INTERCEPTS = ("pooled", "per_upc")
SOURCES = ["upc", "week_end_date", "lift_source"]


def plan4(rows, upc=1001):
    """Plan rows from {week: (feature, display, tpr, avg_discount)}."""
    data = [(upc, pd.Timestamp(w), *v) for w, v in rows.items()]
    return pd.DataFrame(
        data, columns=["upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"]
    )


def switch(monkeypatch, model, intercept="pooled", min_weeks=3, step=None):
    monkeypatch.setattr(fc, "LIFT_MODEL", model)
    monkeypatch.setattr(fc, "LIFT_INTERCEPT", intercept)
    monkeypatch.setattr(fc, "LIFT_MIN_WEEKS_PER_COEF", min_weeks)
    monkeypatch.setattr(fc, "LIFT_SHARE_STEP", step)


def log2_ratio(a, feature, display, discount):
    """The fit data below follow log2(ratio) = a + 2 display + feature + 10 discount."""
    return a + 2 * display + feature + 10 * discount


# Fit design points (feature, display, discount) per model; an input the model does not use is held
# at one value (feature 0, discount 0.1), so it folds into the intercept.
POINTS = {
    "display": [(0.0, 0.5, 0.1), (0.0, 0.75, 0.1), (0.0, 1.0, 0.1)],
    "display_feature": [(0.0, 0.5, 0.1), (0.0, 1.0, 0.1), (1.0, 0.5, 0.1)],
    "display_feature_discount": [(0.0, 0.5, 0.1), (0.0, 1.0, 0.1), (1.0, 0.5, 0.1), (0.0, 0.5, 0.2)],
}
UPC_A = {1001: 1.0, 1002: 2.0}  # per-UPC intercepts in log2; pooled over the same design -> 1.5
# Future plan of every UPC (feature, display, tpr, discount): display, both, price; then nothing.
FUTURE_PLAN = {
    FUTURE[0]: (0.0, 0.6, 0.0, 0.1),
    FUTURE[1]: (1.0, 0.8, 0.0, 0.1),
    FUTURE[2]: (0.0, 0.2, 0.9, 0.15),
}


def regression_inputs(model):
    """1001 and 1002: plain 10 (baseline 10) and two past promotion weeks per design point, ratios
    r / 2 and 2 r around r = 2 ** log2_ratio, so least squares recovers the plane exactly. 1003 is
    plain only (no fit week). Every UPC plans FUTURE_PLAN. Fit ratios span [4, 64] for every model.
    """
    frames, plans = [], []
    for upc, a in UPC_A.items():
        proxies, rows = {ago(k): 10 for k in range(13)}, {}
        for j, (f, d, disc) in enumerate(POINTS[model]):
            r = 2 ** log2_ratio(a, f, d, disc)
            for i, ratio in enumerate((r / 2, 2 * r)):
                week = ago(20 + 2 * j + i)
                proxies[week] = 10 * ratio
                rows[week] = (f, d, 0.0, disc)
        frames.append(ships(proxies, upc))
        plans.append(plan4(rows | FUTURE_PLAN, upc))
    frames.append(ships({ago(k): 10 for k in range(13)}, upc=1003))
    plans.append(plan4(FUTURE_PLAN, 1003))
    return pd.concat(frames, ignore_index=True), pd.concat(plans, ignore_index=True)


def expected_lift(model, a, week):
    f, d, _, disc = FUTURE_PLAN[week]
    f = f if model != "display" else 0.0
    disc = disc if model == "display_feature_discount" else 0.1
    return 2 ** log2_ratio(a, f, d, disc)


ALL = [1001, 1002, 1003]


@pytest.mark.parametrize("model", REGRESSIONS)
def test_pooled_regression_lift_by_hand(monkeypatch, model):
    s, p = regression_inputs(model)
    switch(monkeypatch, model, "pooled")
    got = forecast(s, p, ALL, AS_OF)
    assert_product_rule(got)
    assert (got.baseline_units == 10.0).all()
    for upc in ALL:  # one intercept for every UPC, also 1003 without fit weeks
        own = got[got.upc == upc]
        for week in FUTURE[:3]:
            assert one(own, week)["lift"] == pytest.approx(expected_lift(model, 1.5, week), rel=1e-9)
        assert (own.lift[~own.promo_planned] == 1.0).all()


def test_pooled_display_lift_literal(monkeypatch):
    s, p = regression_inputs("display")
    switch(monkeypatch, "display", "pooled")
    got = forecast(s, p, [1001], AS_OF)
    # log2 = 1.5 + 2 x 0.6 + 1 (feature 0, discount 0.1 folded in) = 3.7
    assert one(got, FUTURE[0])["lift"] == pytest.approx(2**3.7, rel=1e-9)
    assert one(got, FUTURE[0])["forecast_units"] == pytest.approx(10 * 2**3.7, rel=1e-9)


@pytest.mark.parametrize("model", REGRESSIONS)
def test_per_upc_regression_lift_by_hand(monkeypatch, model):
    s, p = regression_inputs(model)
    switch(monkeypatch, "kinds")
    kinds = forecast(s, p, ALL, AS_OF)
    switch(monkeypatch, model, "per_upc")
    got = forecast(s, p, ALL, AS_OF)
    assert_product_rule(got)
    for upc, a in UPC_A.items():
        own = got[got.upc == upc]
        for week in FUTURE[:3]:
            assert one(own, week)["lift"] == pytest.approx(expected_lift(model, a, week), rel=1e-9)
    # 1003 has no fit week: its promotion weeks keep the current (kinds) lift.
    pd.testing.assert_frame_equal(
        got[got.upc == 1003].reset_index(drop=True), kinds[kinds.upc == 1003].reset_index(drop=True)
    )
    assert (got[got.upc == 1003].lift == 1.0).all()  # "two" without own promotion history


def exact_display(displays, upc=1001):
    """One past promotion week per display share d with ratio 2 ** (1 + 2 d) (an exact fit)."""
    proxies, rows = {ago(k): 10 for k in range(13)}, {}
    for j, d in enumerate(displays):
        proxies[ago(20 + j)] = 10 * 2 ** (1 + 2 * d)
        rows[ago(20 + j)] = (0.0, d, 0.0, 0.1)
    return proxies, rows


def test_minimum_weeks_boundary_uses_n_equal_to_3p(monkeypatch):
    proxies, rows = exact_display([0.5, 0.6, 0.7, 0.8, 0.9, 1.0])  # n = 6 = 3 x p (p = 2)
    future = {FUTURE[0]: (0.0, 0.75, 0.0, 0.1)}
    s, p = ships(proxies), plan4(rows | future)
    switch(monkeypatch, "display")
    got = forecast(s, p, [1001], AS_OF)
    assert one(got, FUTURE[0])["lift"] == pytest.approx(2**2.5, rel=1e-9)
    assert fc.lift_sources(s, p, [1001], AS_OF).lift_source.tolist() == ["regression"] + ["none"] * 12
    # n = 5 = 3p - 1: no fit, the current lift everywhere.
    fewer = s[s.week_end_date != pd.Timestamp(ago(25) + WEEK)]
    switch(monkeypatch, "kinds")
    kinds = forecast(fewer, p, [1001], AS_OF)
    switch(monkeypatch, "display")
    pd.testing.assert_frame_equal(forecast(fewer, p, [1001], AS_OF), kinds)
    assert fc.lift_sources(fewer, p, [1001], AS_OF).lift_source.tolist() == ["kinds"] + ["none"] * 12
    # The weeks-per-coefficient count is read at call time: 4 x 2 = 8 > 6.
    switch(monkeypatch, "kinds")
    kinds_all = forecast(s, p, [1001], AS_OF)
    switch(monkeypatch, "display", min_weeks=4)
    pd.testing.assert_frame_equal(forecast(s, p, [1001], AS_OF), kinds_all)
    switch(monkeypatch, "display", min_weeks=2)
    assert one(forecast(fewer, p, [1001], AS_OF), FUTURE[0])["lift"] == pytest.approx(2**2.5, rel=1e-9)


def test_rank_deficient_fit_falls_back_to_kinds(monkeypatch):
    s, p = regression_inputs("display")  # feature is 0 in every fit week
    switch(monkeypatch, "kinds")
    kinds = forecast(s, p, ALL, AS_OF)
    for intercept in INTERCEPTS:
        switch(monkeypatch, "display_feature", intercept)
        pd.testing.assert_frame_equal(forecast(s, p, ALL, AS_OF), kinds)
        sources = fc.lift_sources(s, p, ALL, AS_OF)
        assert set(sources.lift_source) == {"kinds", "none"}


def test_clamp_to_the_fit_ratio_range(monkeypatch):
    proxies, rows = exact_display([0.5, 0.55, 0.6, 0.65, 0.7, 0.75])  # ratios 2 ** 2 .. 2 ** 2.5
    future = {FUTURE[0]: (0.0, 1.0, 0.0, 0.1), FUTURE[1]: (0.0, 0.0, 0.9, 0.1), FUTURE[2]: (0.0, 0.6, 0.0, 0.1)}
    s, p = ships(proxies), plan4(rows | future)
    switch(monkeypatch, "display")
    got = forecast(s, p, [1001], AS_OF)
    assert one(got, FUTURE[0])["lift"] == proxies[ago(25)] / 10.0  # 2 ** 3 clamped to the largest ratio
    assert one(got, FUTURE[1])["lift"] == proxies[ago(20)] / 10.0  # 2 ** 1 clamped to the smallest ratio
    assert one(got, FUTURE[2])["lift"] == pytest.approx(2**2.2, rel=1e-9)  # inside the range
    # Every fit ratio equal: the lift is that value.
    flat = {w: (40 if w in rows else u) for w, u in proxies.items()}
    got = forecast(ships(flat), p, [1001], AS_OF)
    assert [one(got, w)["lift"] for w in FUTURE[:3]] == [4.0, 4.0, 4.0]


def test_missing_discount_at_a_forecast_week_and_in_fit_weeks(monkeypatch):
    model = "display_feature_discount"
    s, p = regression_inputs(model)
    switch(monkeypatch, model, "pooled")
    before = forecast(s, p, ALL, AS_OF)
    # A past promotion week with a missing discount and one with ratio 0 are left out of the fit.
    extra_s = ships({ago(40): 10_000, ago(41): 0}, upc=1001)
    extra_p = plan4({ago(40): (0.0, 0.9, 0.0, float("nan")), ago(41): (0.0, 0.9, 0.0, 0.1)}, 1001)
    s2, p2 = pd.concat([s, extra_s], ignore_index=True), pd.concat([p, extra_p], ignore_index=True)
    after = forecast(s2, p2, ALL, AS_OF)
    pd.testing.assert_series_equal(after.lift, before.lift)
    # A missing discount at 1001's FUTURE[0]: that week only takes the current lift.
    hit = (p2.upc == 1001) & (p2.week_end_date == pd.Timestamp(FUTURE[0]))
    p2.loc[hit, "avg_discount"] = float("nan")
    got = forecast(s2, p2, ALL, AS_OF)
    switch(monkeypatch, "kinds")
    kinds = forecast(s2, p2, ALL, AS_OF)
    switch(monkeypatch, model, "pooled")
    own = got[got.upc == 1001]
    assert one(own, FUTURE[0])["lift"] == one(kinds[kinds.upc == 1001], FUTURE[0])["lift"]
    assert one(own, FUTURE[1])["lift"] == pytest.approx(expected_lift(model, 1.5, FUTURE[1]), rel=1e-9)
    sources = fc.lift_sources(s2, p2, ALL, AS_OF)
    by_cell = {(u, w.date()): v for u, w, v in sources.itertuples(index=False)}
    assert by_cell[(1001, FUTURE[0])] == "kinds"
    assert by_cell[(1001, FUTURE[1])] == by_cell[(1002, FUTURE[0])] == "regression"
    # The display-only model does not read the discount, so the same week stays a regression week.
    switch(monkeypatch, "display", "pooled")
    by_cell = {(u, w.date()): v for u, w, v in fc.lift_sources(s2, p2, ALL, AS_OF).itertuples(index=False)}
    assert by_cell[(1001, FUTURE[0])] == "regression"


@pytest.mark.parametrize("intercept", INTERCEPTS)
@pytest.mark.parametrize("model", REGRESSIONS)
def test_regression_rows_do_not_depend_on_upcs_asked(monkeypatch, model, intercept):
    s, p = regression_inputs(model)
    switch(monkeypatch, model, intercept)
    everything = forecast(s, p, ALL, AS_OF)
    for upc in ALL:
        alone = forecast(s, p, [upc], AS_OF)
        pd.testing.assert_frame_equal(alone, everything[everything.upc == upc].reset_index(drop=True))
        sources = fc.lift_sources(s, p, ALL, AS_OF)
        pd.testing.assert_frame_equal(
            fc.lift_sources(s, p, [upc], AS_OF), sources[sources.upc == upc].reset_index(drop=True)
        )


def test_baseline_and_promo_planned_do_not_depend_on_the_lift_switches(monkeypatch):
    s, p = regression_inputs("display_feature_discount")
    switch(monkeypatch, "kinds")
    kinds = forecast(s, p, ALL, AS_OF)
    for model in REGRESSIONS:
        for intercept in INTERCEPTS:
            for step in (None, 0.1):
                switch(monkeypatch, model, intercept, step=step)
                got = forecast(s, p, ALL, AS_OF)
                assert_product_rule(got)
                pd.testing.assert_frame_equal(got[["upc", "week_end_date"]], kinds[["upc", "week_end_date"]])
                pd.testing.assert_series_equal(got.baseline_units, kinds.baseline_units)
                pd.testing.assert_series_equal(got.promo_planned, kinds.promo_planned)
                assert (got.lift[~got.promo_planned] == 1.0).all()


def test_kinds_ignores_the_other_lift_switches(monkeypatch):
    s, p = regression_inputs("display_feature")
    switch(monkeypatch, "kinds")
    kinds = forecast(s, p, ALL, AS_OF)
    switch(monkeypatch, "kinds", "per_upc", min_weeks=1, step=0.1)
    pd.testing.assert_frame_equal(forecast(s, p, ALL, AS_OF), kinds)
    sources = fc.lift_sources(s, p, ALL, AS_OF)
    assert (sources.lift_source == kinds.promo_planned.map({True: "kinds", False: "none"})).all()


@pytest.mark.parametrize("intercept", INTERCEPTS)
def test_regression_ignores_shipments_after_as_of_plus_7(monkeypatch, intercept):
    s, p = regression_inputs("display_feature")
    switch(monkeypatch, "display_feature", intercept)
    later = pd.concat([ships({FUTURE[0]: 9_000, FUTURE[1]: 9_000}, upc=u) for u in ALL], ignore_index=True)
    got = forecast(pd.concat([s, later], ignore_index=True), p, ALL, AS_OF)
    pd.testing.assert_frame_equal(got, forecast(s, p, ALL, AS_OF))
    pd.testing.assert_frame_equal(
        fc.lift_sources(pd.concat([s, later], ignore_index=True), p, ALL, AS_OF), fc.lift_sources(s, p, ALL, AS_OF)
    )


def test_share_step_rounds_only_the_fit_inputs(monkeypatch):
    # (feature, display) points, three past weeks each; ratios follow the unrounded values.
    points = [(0.04, 0.52), (0.04, 0.96), (0.46, 0.74), (0.46, 0.52)]
    rounded = {0.04: 0.0, 0.46: 0.5, 0.52: 0.5, 0.96: 1.0, 0.74: 0.7, 0.63: 0.6}
    proxies, raw_rows, round_rows = {ago(k): 10 for k in range(13)}, {}, {}
    for j, (f, d) in enumerate(points):
        for i, factor in enumerate((0.5, 1.0, 2.0)):
            week = ago(20 + 3 * j + i)
            proxies[week] = 10 * factor * 2 ** (1 + 2 * d + f)
            raw_rows[week] = (f, d, 0.0, 0.1)
            round_rows[week] = (rounded[f], rounded[d], 0.0, 0.1)
    future_raw = {FUTURE[0]: (0.04, 0.63, 0.0, 0.1), FUTURE[1]: (0.46, 0.0, 0.0, 0.1)}
    future_round = {FUTURE[0]: (0.0, 0.6, 0.0, 0.1), FUTURE[1]: (0.5, 0.0, 0.0, 0.1)}
    s, raw, manual = ships(proxies), plan4(raw_rows | future_raw), plan4(round_rows | future_round)
    switch(monkeypatch, "display_feature")
    plain = forecast(s, raw, [1001], AS_OF)
    by_hand = forecast(s, manual, [1001], AS_OF)
    switch(monkeypatch, "display_feature", step=0.1)
    stepped = forecast(s, raw, [1001], AS_OF)
    assert one(stepped, FUTURE[0])["lift"] == pytest.approx(one(by_hand, FUTURE[0])["lift"], rel=1e-9)
    assert one(stepped, FUTURE[0])["lift"] != pytest.approx(one(plain, FUTURE[0])["lift"], rel=1e-6)
    # Promotion weeks and sub-kinds use the raw shares: feature 0.46 alone is still not a promotion.
    assert not one(stepped, FUTURE[1])["promo_planned"] and one(stepped, FUTURE[1])["lift"] == 1.0
    pd.testing.assert_series_equal(stepped.promo_planned, plain.promo_planned)
    pd.testing.assert_series_equal(stepped.baseline_units, plain.baseline_units)


def test_lift_switches_are_read_at_call_time(monkeypatch):
    s, p = regression_inputs("display_feature")
    frames = {}
    for key in (("kinds", "pooled"), ("display_feature", "pooled"), ("display_feature", "per_upc"), ("display", "per_upc")):
        switch(monkeypatch, *key)
        frames[key] = forecast(s, p, ALL, AS_OF).lift
    values = list(frames.values())
    assert all(not a.equals(b) for i, a in enumerate(values) for b in values[i + 1 :])


def test_module_lift_switches_are_in_range():
    model, intercept, min_weeks, step = MODULE_LIFT_SWITCHES
    assert model in ("kinds", *REGRESSIONS) and intercept in INTERCEPTS
    assert min_weeks == 3  # fixed before the tune run
    assert step is None  # only the leakage reference run patches it


# --- lift_sources ------------------------------------------------------------------------------------


@pytest.mark.parametrize("intercept", INTERCEPTS)
def test_lift_sources_rows_match_forecast(monkeypatch, intercept):
    s, p = regression_inputs("display")
    switch(monkeypatch, "display", intercept)
    got = forecast(s, p, ALL, AS_OF)
    sources = fc.lift_sources(s, p, ALL, AS_OF)
    assert list(sources.columns) == SOURCES
    pd.testing.assert_frame_equal(sources[["upc", "week_end_date"]], got[["upc", "week_end_date"]])
    expected = {"none", "kinds", "regression"} if intercept == "per_upc" else {"none", "regression"}
    assert set(sources.lift_source) == expected
    assert (sources.lift_source[~got.promo_planned] == "none").all()
    expected_1003 = "kinds" if intercept == "per_upc" else "regression"
    for upc in ALL:
        own = sources[sources.upc == upc].lift_source.tolist()
        promo = expected_1003 if upc == 1003 else "regression"
        assert own == [promo] * 3 + ["none"] * 10


def test_lift_sources_without_rows_and_with_post_promotion_weeks(monkeypatch):
    switch(monkeypatch, "display")
    empty = fc.lift_sources(ships({AS_OF - 13 * WEEK: 10}), no_plan(), [1001], AS_OF)
    assert empty.empty and list(empty.columns) == SOURCES
    # A post-promotion week takes the post-promotion factor but is not a promotion week: "none".
    pin(monkeypatch, post_promo=True)
    s, shares = post_history()
    p = plan(shares | {FUTURE[0]: (1.0, 0, 0)})
    got = forecast(s, p, [1001], AS_OF)
    sources = fc.lift_sources(s, p, [1001], AS_OF)
    assert one(got, FUTURE[1])["lift"] == 1.375
    assert sources.lift_source.tolist() == ["kinds"] + ["none"] * 12  # two fit weeks: no fit


# --- LIFT_PRICE, LIFT_SMEAR, LIFT_HALF_LIFE_WEEKS: switches of the continuous lift -----------------


def test_module_fit_switches_are_the_0016_model():
    assert MODULE_FIT_SWITCHES == ("regression", False, None)


def cells(frame, column):
    return {(u, w.date()): v for u, w, v in frame[["upc", "week_end_date", column]].itertuples(index=False)}


def test_price_kinds_takes_the_kinds_lift_on_price_weeks_only(monkeypatch):
    model = "display_feature_discount"
    s, p = regression_inputs(model)  # FUTURE[2] is a price week for every UPC
    switch(monkeypatch, model)
    fitted = forecast(s, p, ALL, AS_OF)
    fit_switch(monkeypatch, price="kinds")
    got = forecast(s, p, ALL, AS_OF)
    assert_product_rule(got)
    # 1001's past ratios 4, 16, 8, 32, 8, 32, 8, 32 have no price week: "two" takes their median 12.
    # 1002 doubles every ratio: 24. 1003 has no promotion history: 1.
    for upc, lift in ((1001, 12.0), (1002, 24.0), (1003, 1.0)):
        assert one(got[got.upc == upc], FUTURE[2])["lift"] == lift
    # The fit is unchanged: the other promotion weeks keep the fitted lift of the pooled plane.
    for week in FUTURE[:2]:
        for upc in ALL:
            assert one(got[got.upc == upc], week)["lift"] == pytest.approx(expected_lift(model, 1.5, week), rel=1e-9)
    price_week = got.week_end_date == pd.Timestamp(FUTURE[2])
    pd.testing.assert_frame_equal(got[~price_week], fitted[~price_week])
    sources = fc.lift_sources(s, p, ALL, AS_OF)
    assert set(sources[price_week].lift_source) == {"price"}
    assert set(sources[~price_week].lift_source) == {"regression", "none"}


def test_price_kinds_source_conditions(monkeypatch):
    s, p = regression_inputs("display")
    # Without a usable fit the price week still says "price"; the strong weeks say "kinds".
    switch(monkeypatch, "display", min_weeks=100)
    fit_switch(monkeypatch, price="kinds")
    by_cell = cells(fc.lift_sources(s, p, ALL, AS_OF), "lift_source")
    assert [by_cell[(1001, w)] for w in FUTURE[:4]] == ["kinds", "kinds", "price", "none"]
    # LIFT_PRICE "regression": the price week is fitted like any other.
    switch(monkeypatch, "display")
    fit_switch(monkeypatch)
    by_cell = cells(fc.lift_sources(s, p, ALL, AS_OF), "lift_source")
    assert [by_cell[(1001, w)] for w in FUTURE[:4]] == ["regression"] * 3 + ["none"]
    # LIFT_MODEL "kinds": every promotion week is "kinds", whatever LIFT_PRICE is.
    switch(monkeypatch, "kinds")
    fit_switch(monkeypatch, price="kinds")
    by_cell = cells(fc.lift_sources(s, p, ALL, AS_OF), "lift_source")
    assert [by_cell[(1001, w)] for w in FUTURE[:4]] == ["kinds"] * 3 + ["none"]


def smear_inputs():
    """Display-only fit data, one week each: display 0.5 at ago(20..22) with ratios 8, 2, 2 and display
    1.0 at ago(23..25) with ratio 8. The plain baseline is 10. Plan: FUTURE[0..2] at display 1.0, 0.75
    and 0.5. The fit ratio range is [2, 8].
    """
    proxies, rows = {ago(k): 10 for k in range(13)}, {}
    for k, d, ratio in ((20, 0.5, 8), (21, 0.5, 2), (22, 0.5, 2), (23, 1.0, 8), (24, 1.0, 8), (25, 1.0, 8)):
        proxies[ago(k)] = 10 * ratio
        rows[ago(k)] = (0.0, d, 0.0, 0.1)
    future = {FUTURE[0]: (0.0, 1.0, 0.0, 0.1), FUTURE[1]: (0.0, 0.75, 0.0, 0.1), FUTURE[2]: (0.0, 0.5, 0.0, 0.1)}
    return ships(proxies), plan4(rows | future)


def test_smear_multiplies_the_fitted_lift_then_clamps(monkeypatch):
    s, p = smear_inputs()
    switch(monkeypatch, "display")
    plain = forecast(s, p, [1001], AS_OF)
    # Two display values and two coefficients: the fit goes through each group's mean log2 ratio,
    # 5/3 at 0.5 and 3 at 1.0. Log2 residuals: 4/3, -2/3, -2/3 and 0, 0, 0.
    assert [one(plain, w)["lift"] for w in FUTURE[:3]] == pytest.approx([8.0, 2 ** (7 / 3), 2 ** (5 / 3)], rel=1e-9)
    fit_switch(monkeypatch, smear=True)
    got = forecast(s, p, [1001], AS_OF)
    assert_product_rule(got)
    smear = (2 ** (4 / 3) + 2 * 2 ** (-2 / 3) + 3) / 6  # mean of exp(residual), about 1.13
    assert one(got, FUTURE[0])["lift"] == 8.0  # 8 x 1.13 clamped to the largest fit ratio
    assert one(got, FUTURE[1])["lift"] == pytest.approx(2 ** (7 / 3) * smear, rel=1e-9)
    assert one(got, FUTURE[2])["lift"] == pytest.approx(2 ** (5 / 3) * smear, rel=1e-9)
    assert fc.lift_sources(s, p, [1001], AS_OF).lift_source.tolist() == ["regression"] * 3 + ["none"] * 10


def test_smear_is_not_applied_to_fallback_weeks(monkeypatch):
    model = "display_feature_discount"
    s, p = regression_inputs(model)
    hit = (p.upc == 1001) & (p.week_end_date == pd.Timestamp(FUTURE[0]))
    p.loc[hit, "avg_discount"] = float("nan")  # that week alone takes the kinds lift
    switch(monkeypatch, "kinds")
    kinds = forecast(s, p, ALL, AS_OF)
    switch(monkeypatch, model, "per_upc")
    fit_switch(monkeypatch, smear=True)
    got = forecast(s, p, ALL, AS_OF)
    assert one(got[got.upc == 1001], FUTURE[0])["lift"] == one(kinds[kinds.upc == 1001], FUTURE[0])["lift"]
    # 1003 has no fit week under "per_upc": every row equals the kinds forecast.
    pd.testing.assert_frame_equal(
        got[got.upc == 1003].reset_index(drop=True), kinds[kinds.upc == 1003].reset_index(drop=True)
    )
    # Fitted weeks: per-UPC residuals are +-log 2, so the smear is (1/2 + 2) / 2 = 1.25.
    assert one(got[got.upc == 1001], FUTURE[1])["lift"] == pytest.approx(
        expected_lift(model, 1.0, FUTURE[1]) * 1.25, rel=1e-9
    )
    # No usable fit at all: the smear changes nothing.
    switch(monkeypatch, model, min_weeks=100)
    pd.testing.assert_frame_equal(forecast(s, p, ALL, AS_OF), kinds)


def test_pooled_smear_by_hand(monkeypatch):
    model = "display_feature_discount"
    s, p = regression_inputs(model)
    switch(monkeypatch, model)
    fit_switch(monkeypatch, smear=True)
    got = forecast(s, p, ALL, AS_OF)
    # Pooled intercept 1.5: log2 residuals are -0.5 +- 1 for 1001 and 0.5 +- 1 for 1002, equally often.
    smear = (2**-1.5 + 2**-0.5 + 2**0.5 + 2**1.5) / 4
    for week in FUTURE[:3]:
        lift = min(expected_lift(model, 1.5, week) * smear, 64.0)
        assert one(got[got.upc == 1003], week)["lift"] == pytest.approx(lift, rel=1e-9)


def test_half_life_weighted_least_squares_by_hand(monkeypatch):
    s, p = smear_inputs()
    switch(monkeypatch, "display")
    # H = 1: weights 0.5 ** age, so ago(20), ago(21), ago(22) weigh 4 : 2 : 1. The group mean at 0.5
    # becomes (4 x 3 + 2 x 1 + 1 x 1) / 7 = 15/7 in log2; the group at 1.0 stays at 3.
    fit_switch(monkeypatch, half_life=1)
    got = forecast(s, p, [1001], AS_OF)
    assert_product_rule(got)
    expected = [8.0, 2 ** ((15 / 7 + 3) / 2), 2 ** (15 / 7)]
    assert [one(got, w)["lift"] for w in FUTURE[:3]] == pytest.approx(expected, rel=1e-9)
    # H = 52, the trial value: the same closed form with weights 0.5 ** (age / 52).
    fit_switch(monkeypatch, half_life=52)
    w = {k: 0.5 ** (k / 52) for k in (20, 21, 22)}
    mean = (3 * w[20] + w[21] + w[22]) / sum(w.values())
    got = forecast(s, p, [1001], AS_OF)
    assert one(got, FUTURE[2])["lift"] == pytest.approx(2**mean, rel=1e-9)
    assert one(got, FUTURE[1])["lift"] == pytest.approx(2 ** ((mean + 3) / 2), rel=1e-9)


def test_half_life_ignores_shipments_after_as_of_plus_7(monkeypatch):
    s, p = smear_inputs()
    switch(monkeypatch, "display")
    fit_switch(monkeypatch, half_life=1)
    a = forecast(s, p, [1001], AS_OF)
    # A shipment past as-of + 7 days is never read, so it enters neither the fit nor the weights.
    later = ships({FUTURE[0]: 9_000, FUTURE[1]: 9_000})
    pd.testing.assert_frame_equal(forecast(pd.concat([s, later], ignore_index=True), p, [1001], AS_OF), a)


def test_half_life_keeps_the_count_and_rank_conditions_unweighted(monkeypatch):
    # Six fit weeks, p = 2: with H = 1 their weights sum to about 2 ** -19, yet the fit is used.
    s, p = smear_inputs()
    switch(monkeypatch, "display")
    fit_switch(monkeypatch, half_life=1)
    assert fc.lift_sources(s, p, [1001], AS_OF).lift_source.tolist() == ["regression"] * 3 + ["none"] * 10
    # Five fit weeks: no fit, with or without weights.
    fewer = s[s.week_end_date != pd.Timestamp(ago(25) + WEEK)]
    switch(monkeypatch, "kinds")
    kinds = forecast(fewer, p, [1001], AS_OF)
    switch(monkeypatch, "display")
    pd.testing.assert_frame_equal(forecast(fewer, p, [1001], AS_OF), kinds)
    # Rank deficient (feature 0 in every fit week): no fit, with or without weights.
    s, p = regression_inputs("display")
    switch(monkeypatch, "kinds")
    kinds = forecast(s, p, ALL, AS_OF)
    switch(monkeypatch, "display_feature")
    fit_switch(monkeypatch, smear=True, half_life=52)
    pd.testing.assert_frame_equal(forecast(s, p, ALL, AS_OF), kinds)


def test_smear_and_half_life_together_by_hand(monkeypatch):
    s, p = smear_inputs()
    switch(monkeypatch, "display")
    fit_switch(monkeypatch, smear=True, half_life=1)
    got = forecast(s, p, [1001], AS_OF)
    assert_product_rule(got)
    # Weights relative to ago(25): 32, 16, 8 at display 0.5 (ratios 8, 2, 2) and 4, 2, 1 at 1.0.
    # Weighted fit: 15/7 at 0.5 and 3 at 1.0; log2 residuals 6/7, -8/7, -8/7 and 0, 0, 0.
    smear = (32 * 2 ** (6 / 7) + 24 * 2 ** (-8 / 7) + 7) / 63  # weighted mean, about 1.20
    assert one(got, FUTURE[0])["lift"] == 8.0  # 8 x 1.20 clamped
    assert one(got, FUTURE[1])["lift"] == pytest.approx(2 ** ((15 / 7 + 3) / 2) * smear, rel=1e-9)
    assert one(got, FUTURE[2])["lift"] == pytest.approx(2 ** (15 / 7) * smear, rel=1e-9)


def test_kinds_model_ignores_the_three_fit_switches(monkeypatch):
    s, p = regression_inputs("display_feature_discount")
    switch(monkeypatch, "kinds")
    kinds, sources = forecast(s, p, ALL, AS_OF), fc.lift_sources(s, p, ALL, AS_OF)
    fit_switch(monkeypatch, price="kinds", smear=True, half_life=52)
    pd.testing.assert_frame_equal(forecast(s, p, ALL, AS_OF), kinds)
    pd.testing.assert_frame_equal(fc.lift_sources(s, p, ALL, AS_OF), sources)


@pytest.mark.parametrize(
    "fit", [("kinds", False, None), ("regression", True, None), ("regression", False, 52), ("kinds", True, 52)]
)
def test_fit_switches_keep_baselines_promo_planned_and_off_promotion_weeks(monkeypatch, fit):
    s, p = regression_inputs("display_feature_discount")
    switch(monkeypatch, "display_feature_discount")
    before = forecast(s, p, ALL, AS_OF)
    fit_switch(monkeypatch, *fit)
    got = forecast(s, p, ALL, AS_OF)
    assert_product_rule(got)
    pd.testing.assert_frame_equal(got[~got.promo_planned], before[~before.promo_planned])
    pd.testing.assert_series_equal(got.baseline_units, before.baseline_units)
    pd.testing.assert_series_equal(got.promo_planned, before.promo_planned)
    # The fit and the smear read every shipment UPC, whatever `upcs` is.
    for upc in ALL:
        pd.testing.assert_frame_equal(forecast(s, p, [upc], AS_OF), got[got.upc == upc].reset_index(drop=True))
