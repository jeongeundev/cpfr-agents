"""Manufacturer export policy: judgment order and row selection on hand-built synthetic frames."""

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from cpfr.manufacturer import policy
from cpfr.manufacturer.policy import FORECAST, HORIZON_DAYS, PROMO_PLAN, SHIPMENTS, SHIPMENT_LAG_DAYS, compute, decide

OWN = {1001, 1002}
AS_OF = dt.date(2011, 1, 26)
HORIZON_END = AS_OF + dt.timedelta(days=HORIZON_DAYS)
WEEK = dt.timedelta(days=7)


def _weeks(first: dt.date, n: int) -> list[dt.date]:
    return [first + i * WEEK for i in range(n)]


def promo_frame(weeks, upcs=(1002, 1001)):
    """Plan rows in reverse key order so sorting is visible; avg_discount has a NaN."""
    rows = [
        (u, pd.Timestamp(w), 0.5, 0.0, 0.25, np.nan if i == 0 else 0.1234567)
        for u in upcs
        for i, w in enumerate(reversed(weeks))
    ]
    return pd.DataFrame(
        rows, columns=["upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"]
    )


def ship_frame(weeks, upcs=(1002, 1001)):
    rows = [(u, pd.Timestamp(w), i + 1, (i + 1) * 12) for u in upcs for i, w in enumerate(reversed(weeks))]
    return pd.DataFrame(rows, columns=["upc", "week_end_date", "cases", "units"])


def _dates(df):
    return sorted({d.date() for d in pd.to_datetime(df.week_end_date)})


# --- decide: judgment order ------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        {"start": "2011/01/05"},
        {"end": "20110105"},
        {"start": 20110105},
        {"start": "2011-02-02", "end": "2011-01-05"},
        {"upcs": ["abc"]},
        {"upcs": [1.5]},
        {"upcs": [True]},
        {"upcs": 1001},
    ],
)
def test_malformed_args_are_invalid(params):
    for request in (PROMO_PLAN, SHIPMENTS, FORECAST):
        assert decide(request, params, OWN, HORIZON_END) == ("deny", "invalid_request")


def test_unknown_request_is_invalid():
    assert decide("sales_weekly", {}, OWN, HORIZON_END) == ("deny", "invalid_request")


def test_invalid_wins_over_later_rules():
    # A competitor UPC and a beyond-horizon date, but the date format is wrong first.
    params = {"upcs": [9999], "start": "bad", "end": str(HORIZON_END + WEEK)}
    assert decide(PROMO_PLAN, params, OWN, HORIZON_END) == ("deny", "invalid_request")


def test_competitor_upc_mixed_in_denies_whole_request():
    for request in (PROMO_PLAN, SHIPMENTS, FORECAST):
        assert decide(request, {"upcs": [1001, 9999]}, OWN, HORIZON_END) == ("deny", "not_own_product")


def test_not_own_wins_over_beyond_horizon():
    params = {"upcs": [9999], "end": str(HORIZON_END + WEEK)}
    assert decide(PROMO_PLAN, params, OWN, HORIZON_END) == ("deny", "not_own_product")


def test_upcs_as_strings_and_integral_floats_are_read():
    assert decide(SHIPMENTS, {"upcs": ["1001", 1002.0]}, OWN, HORIZON_END) == ("allow", "ok")


def test_promo_end_past_horizon_denied_exact_horizon_allowed():
    assert decide(PROMO_PLAN, {"end": str(HORIZON_END + WEEK)}, OWN, HORIZON_END) == ("deny", "beyond_horizon")
    assert decide(PROMO_PLAN, {"end": str(HORIZON_END)}, OWN, HORIZON_END) == ("allow", "ok")


def test_promo_start_alone_past_horizon_denied():
    assert decide(PROMO_PLAN, {"start": str(HORIZON_END + WEEK)}, OWN, HORIZON_END) == ("deny", "beyond_horizon")


def test_promo_end_omitted_is_allowed_and_past_unbounded():
    assert decide(PROMO_PLAN, {}, OWN, HORIZON_END) == ("allow", "ok")
    assert decide(PROMO_PLAN, {"start": "2000-01-05", "upcs": []}, OWN, HORIZON_END) == ("allow", "ok")


def test_shipments_have_no_horizon_rule():
    far = str(HORIZON_END + 10 * WEEK)
    assert decide(SHIPMENTS, {"start": far, "end": far}, OWN, HORIZON_END) == ("allow", "ok")


def test_constants():
    assert HORIZON_DAYS == 91 and SHIPMENT_LAG_DAYS == 7


# --- compute ----------------------------------------------------------------------------


def test_compute_refuses_non_allowed_requests():
    frame = promo_frame(_weeks(AS_OF, 3))
    with pytest.raises(ValueError):
        compute(PROMO_PLAN, {"start": "bad"}, frame, AS_OF)
    with pytest.raises(ValueError):
        compute(PROMO_PLAN, {"end": str(HORIZON_END + WEEK)}, frame, AS_OF)
    with pytest.raises(ValueError):
        compute("sales_weekly", {}, frame, AS_OF)


def test_promo_plan_values_unchanged_and_sorted():
    weeks = _weeks(AS_OF - 3 * WEEK, 6)
    frame = promo_frame(weeks)
    got = compute(PROMO_PLAN, {}, frame, AS_OF)
    assert list(got.columns) == ["upc", "week_end_date", *policy.PROMO_COLUMNS]
    expected = frame.sort_values(["upc", "week_end_date"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(got, expected)
    assert got.avg_discount.isna().sum() == 2  # NaN passes through for the tool to render as null


def test_promo_plan_end_omitted_stops_at_horizon_end():
    weeks = _weeks(AS_OF - 30 * WEEK, 60)
    got = compute(PROMO_PLAN, {"upcs": [1001]}, promo_frame(weeks), AS_OF)
    assert set(got.upc) == {1001}
    assert max(_dates(got)) <= HORIZON_END
    assert max(_dates(got)) > HORIZON_END - WEEK
    assert min(_dates(got)) == weeks[0]  # no lower bound on past plan weeks


def test_promo_plan_start_end_inclusive():
    weeks = _weeks(AS_OF, 6)
    got = compute(PROMO_PLAN, {"start": str(weeks[1]), "end": str(weeks[3])}, promo_frame(weeks), AS_OF)
    assert _dates(got) == weeks[1:4]


def test_promo_week_without_row_is_not_filled():
    weeks = _weeks(AS_OF, 4)
    frame = promo_frame([weeks[0], weeks[3]])
    got = compute(PROMO_PLAN, {"start": str(weeks[0]), "end": str(weeks[3])}, frame, AS_OF)
    assert _dates(got) == [weeks[0], weeks[3]]


def test_shipments_include_as_of_plus_7_exclude_plus_14_and_clip():
    weeks = _weeks(AS_OF - 2 * WEEK, 6)
    frame = ship_frame(weeks)
    got = compute(SHIPMENTS, {"end": str(AS_OF + 10 * WEEK)}, frame, AS_OF)
    dates = _dates(got)
    assert AS_OF + WEEK in dates
    assert AS_OF + 2 * WEEK not in dates
    assert max(dates) == AS_OF + WEEK


def test_shipments_start_past_bound_is_empty_allow():
    frame = ship_frame(_weeks(AS_OF, 4))
    got = compute(SHIPMENTS, {"start": str(AS_OF + 2 * WEEK)}, frame, AS_OF)
    assert got.empty
    assert list(got.columns) == ["upc", "week_end_date", "cases", "units"]


def test_shipments_values_unchanged_integers_and_sorted():
    weeks = _weeks(AS_OF - 3 * WEEK, 4)
    frame = ship_frame(weeks)
    got = compute(SHIPMENTS, {"upcs": [1002, 1001]}, frame, AS_OF)
    pd.testing.assert_frame_equal(got, frame.sort_values(["upc", "week_end_date"]).reset_index(drop=True))
    assert pd.api.types.is_integer_dtype(got.units) and pd.api.types.is_integer_dtype(got.cases)


def test_compute_reapplies_upc_and_date_filters():
    weeks = _weeks(AS_OF - 3 * WEEK, 4)
    frame = ship_frame(weeks)
    got = compute(SHIPMENTS, {"upcs": ["1002"], "start": str(weeks[1]), "end": str(weeks[2])}, frame, AS_OF)
    assert set(got.upc) == {1002}
    assert _dates(got) == weeks[1:3]


# --- forecast_weekly -------------------------------------------------------------------


def forecast_frame(upcs=(1002, 1001), n=13):
    """Forecast rows for the n weeks after AS_OF, in reverse key order so sorting is visible."""
    rows = [
        (u, pd.Timestamp(AS_OF + k * WEEK), 10.0 * k, 10.0, float(k), k % 2 == 0)
        for u in upcs
        for k in range(n, 0, -1)
    ]
    return pd.DataFrame(
        rows, columns=["upc", "week_end_date", "forecast_units", "baseline_units", "lift", "promo_planned"]
    )


def test_forecast_code():
    assert FORECAST == "forecast_weekly"
    assert FORECAST in policy.REQUESTS
    assert policy.FORECAST_COLUMNS == ["forecast_units", "baseline_units", "lift", "promo_planned"]


def test_forecast_judgment_order():
    assert decide(FORECAST, {"upcs": [9999], "end": str(HORIZON_END + WEEK)}, OWN, HORIZON_END) == (
        "deny",
        "not_own_product",
    )
    assert decide(FORECAST, {"end": str(HORIZON_END + WEEK)}, OWN, HORIZON_END) == ("deny", "beyond_horizon")
    assert decide(FORECAST, {"start": str(HORIZON_END + WEEK)}, OWN, HORIZON_END) == ("deny", "beyond_horizon")
    assert decide(FORECAST, {"end": str(HORIZON_END)}, OWN, HORIZON_END) == ("allow", "ok")
    assert decide(FORECAST, {}, OWN, HORIZON_END) == ("allow", "ok")
    assert decide(FORECAST, {"start": "2000-01-05", "upcs": []}, OWN, HORIZON_END) == ("allow", "ok")


def test_forecast_compute_defaults_to_all_thirteen_weeks_sorted():
    frame = forecast_frame()
    got = compute(FORECAST, {}, frame, AS_OF)
    assert list(got.columns) == ["upc", "week_end_date", *policy.FORECAST_COLUMNS]
    expected = frame.sort_values(["upc", "week_end_date"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(got, expected)
    assert _dates(got) == [AS_OF + k * WEEK for k in range(1, 14)]


def test_forecast_compute_slices_start_end_inclusive_and_upcs():
    got = compute(
        FORECAST, {"upcs": ["1001"], "start": str(AS_OF + 2 * WEEK), "end": str(AS_OF + 4 * WEEK)}, forecast_frame(), AS_OF
    )
    assert set(got.upc) == {1001}
    assert _dates(got) == [AS_OF + k * WEEK for k in (2, 3, 4)]


def test_forecast_compute_has_no_rows_at_or_before_as_of():
    frame = forecast_frame()
    past = frame.iloc[:1].assign(week_end_date=pd.Timestamp(AS_OF))  # a stray row at the as-of week
    got = compute(FORECAST, {"start": str(AS_OF - 10 * WEEK), "end": str(AS_OF)}, pd.concat([frame, past]), AS_OF)
    assert got.empty
    assert list(got.columns) == ["upc", "week_end_date", *policy.FORECAST_COLUMNS]


def test_forecast_compute_refuses_beyond_horizon():
    with pytest.raises(ValueError):
        compute(FORECAST, {"end": str(HORIZON_END + WEEK)}, forecast_frame(), AS_OF)
