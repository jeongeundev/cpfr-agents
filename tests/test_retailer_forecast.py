"""Retailer baseline forecast from ① (own_chain_weekly) rows: hand-computed cases on built frames."""

import pandas as pd
import pytest

from cpfr.evaluation.tune import LEVEL_WEIGHTS
from cpfr.retailer import forecast as fc
from cpfr.retailer import policy
from cpfr.retailer.store import RetailerStore

AS_OF = pd.Timestamp("2020-06-28")
MODULE_LEVEL_WEIGHT = fc.LEVEL_WEIGHT  # read before any test pins it


@pytest.fixture(autouse=True)
def current_model(monkeypatch):
    """Pin the level blend off (the decision 0009 model) so hand-computed numbers hold."""
    monkeypatch.setattr(fc, "LEVEL_WEIGHT", 0.0)


def week(k: int) -> pd.Timestamp:
    """The week k weeks after AS_OF (negative for earlier weeks)."""
    return AS_OF + pd.Timedelta(days=7 * k)


def chain_row(upc, k, units, feature=0.0, display=0.0, tpr=0.0):
    return {
        "upc": upc,
        "week_end_date": week(k),
        "units": float(units),
        "spend": float(units),
        "avg_price": 1.0,
        "avg_base_price": 1.0,
        "feature_share": feature,
        "display_share": display,
        "tpr_share": tpr,
    }


def frame(rows):
    return pd.DataFrame(rows, columns=["upc", "week_end_date", *policy.SALES_COLUMNS])


def test_constants():
    assert fc.PROMO_THRESHOLD == 0.5
    assert fc.WINDOW_WEEKS == 13
    assert fc.HORIZON_WEEKS == 13
    assert fc.BASELINE_WEEKS == 13  # fixed; chosen on the dev origins in decision 0009
    assert MODULE_LEVEL_WEIGHT in LEVEL_WEIGHTS  # a point of the tune grid


def test_baseline_excludes_promo_weeks():
    rows = frame(
        [
            chain_row(1, -3, 100),
            chain_row(1, -2, 500, feature=0.5),  # promo exactly at threshold
            chain_row(1, -1, 120, display=0.49),  # below threshold: not promo
            chain_row(1, 0, 400, tpr=0.9),
            chain_row(1, -4, 90),
        ]
    )
    out, evidence = fc.forecast(rows, [1], AS_OF)
    # non-promo weeks -4, -3, -1: units 90, 100, 120 -> median 100
    assert list(out.columns) == ["upc", "week_end_date", "retailer_forecast"]
    assert (out.retailer_forecast == 100.0).all()
    assert evidence == [
        {
            "upc": 1,
            "baseline_units": 100.0,
            "weeks": [
                {"week_end_date": week(-4).strftime("%Y-%m-%d"), "units": 90},
                {"week_end_date": week(-3).strftime("%Y-%m-%d"), "units": 100},
                {"week_end_date": week(-1).strftime("%Y-%m-%d"), "units": 120},
            ],
        }
    ]


def test_even_count_median_is_mean_of_middle_two():
    rows = frame([chain_row(1, -1, 10), chain_row(1, 0, 13)])
    out, evidence = fc.forecast(rows, [1], AS_OF)
    assert evidence[0]["baseline_units"] == 11.5
    assert (out.retailer_forecast == 11.5).all()


def test_fallback_when_every_window_week_is_promo():
    rows = frame([chain_row(1, -2, 10, feature=1.0), chain_row(1, -1, 30, display=0.6), chain_row(1, 0, 20, tpr=0.7)])
    out, evidence = fc.forecast(rows, [1], AS_OF)
    assert evidence[0]["baseline_units"] == 20.0
    assert [w["units"] for w in evidence[0]["weeks"]] == [10, 30, 20]
    assert (out.retailer_forecast == 20.0).all()


def test_suppressed_cell_absent_from_rows_is_not_used():
    # Week -1 was suppressed by ① (not in chain_rows): baseline uses weeks -2 and 0 only.
    rows = frame([chain_row(1, -2, 10), chain_row(1, 0, 30)])
    _, evidence = fc.forecast(rows, [1], AS_OF)
    assert evidence[0]["baseline_units"] == 20.0
    assert [w["week_end_date"] for w in evidence[0]["weeks"]] == [
        week(-2).strftime("%Y-%m-%d"),
        week(0).strftime("%Y-%m-%d"),
    ]


def test_rows_after_as_of_are_not_used():
    rows = frame([chain_row(1, 0, 10), chain_row(1, 1, 1000), chain_row(1, 5, 1000)])
    out, evidence = fc.forecast(rows, [1], AS_OF)
    assert evidence[0]["baseline_units"] == 10.0
    assert [w["units"] for w in evidence[0]["weeks"]] == [10]
    assert (out.retailer_forecast == 10.0).all()


def test_rows_outside_recent_window_are_not_used():
    # Window is AS_OF - 84 days .. AS_OF, both ends included (weeks -12 .. 0).
    rows = frame([chain_row(1, -13, 1000), chain_row(1, -12, 10), chain_row(1, -20, 1000), chain_row(1, 0, 20)])
    _, evidence = fc.forecast(rows, [1], AS_OF)
    assert evidence[0]["baseline_units"] == 15.0
    assert [w["week_end_date"] for w in evidence[0]["weeks"]] == [
        week(-12).strftime("%Y-%m-%d"),
        week(0).strftime("%Y-%m-%d"),
    ]


def test_upc_without_window_rows_has_no_forecast():
    rows = frame([chain_row(1, 0, 10), chain_row(2, -13, 50), chain_row(2, 1, 50)])
    out, evidence = fc.forecast(rows, [1, 2, 3], AS_OF)
    assert set(out.upc) == {1}
    assert [e["upc"] for e in evidence] == [1]


def test_only_requested_upcs_are_forecast():
    rows = frame([chain_row(1, 0, 10), chain_row(2, 0, 20)])
    out, evidence = fc.forecast(rows, [2], AS_OF)
    assert set(out.upc) == {2}
    assert [e["upc"] for e in evidence] == [2]


def test_thirteen_forecast_weeks_after_as_of():
    rows = frame([chain_row(2, 0, 20), chain_row(1, -1, 10)])
    out, evidence = fc.forecast(rows, [2, 1], AS_OF)
    expected_weeks = [week(k) for k in range(1, 14)]
    assert len(out) == 26
    assert list(out.upc) == [1] * 13 + [2] * 13
    for upc in (1, 2):
        assert list(out[out.upc == upc].week_end_date) == expected_weeks
    assert list(out[out.upc == 1].retailer_forecast) == [10.0] * 13
    assert list(out[out.upc == 2].retailer_forecast) == [20.0] * 13
    assert [e["upc"] for e in evidence] == [1, 2]


def test_no_rows_gives_empty_frame():
    out, evidence = fc.forecast(frame([]), [1], AS_OF)
    assert out.empty
    assert list(out.columns) == ["upc", "week_end_date", "retailer_forecast"]
    assert evidence == []


def test_as_of_accepts_iso_string():
    rows = frame([chain_row(1, 0, 10)])
    a = fc.forecast(rows, [1], AS_OF)
    b = fc.forecast(rows, [1], AS_OF.strftime("%Y-%m-%d"))
    pd.testing.assert_frame_equal(a[0], b[0])
    assert a[1] == b[1]


def test_deterministic_and_input_order_independent():
    rows = frame([chain_row(1, -2, 10), chain_row(1, -1, 40, feature=1.0), chain_row(1, 0, 30), chain_row(2, 0, 5)])
    a = fc.forecast(rows, [1, 2], AS_OF)
    b = fc.forecast(rows.iloc[::-1].reset_index(drop=True), [2, 1], AS_OF)
    pd.testing.assert_frame_equal(a[0], b[0])
    assert a[1] == b[1]


def test_input_frame_is_not_modified():
    rows = frame([chain_row(1, 0, 10), chain_row(1, 3, 99)])
    before = rows.copy()
    fc.forecast(rows, [1], AS_OF)
    pd.testing.assert_frame_equal(rows, before)


def test_column_contract_with_policy_compute(retailer_data_dir):
    """chain_rows built through the real ① policy on the synthetic retailer store."""
    as_of = "2011-02-09"
    store = RetailerStore(retailer_data_dir, as_of)
    products = store.products()
    upcs = [1001, 1002]
    assert policy.decide("KELLOGG", policy.OWN_CHAIN, {}, products) == ("allow", "ok")
    rows, _, _ = policy.compute("KELLOGG", policy.OWN_CHAIN, {}, products, store.pos(upcs=upcs))

    out, evidence = fc.forecast(rows, upcs, as_of)

    assert [e["upc"] for e in evidence] == upcs
    for e in evidence:
        mine = rows[rows.upc == e["upc"]]
        promo = mine[["feature_share", "display_share", "tpr_share"]].max(axis=1) >= 0.5
        used = mine[~promo]
        assert [w["week_end_date"] for w in e["weeks"]] == list(used.week_end_date.dt.strftime("%Y-%m-%d"))
        assert [w["units"] for w in e["weeks"]] == [int(u) for u in used.units]
        assert e["baseline_units"] == pytest.approx(float(used.units.median()))
        assert (out[out.upc == e["upc"]].retailer_forecast == e["baseline_units"]).all()
    # UPC 1001 is on feature in every store in 2011-01-12, so that week is not in its evidence.
    assert "2011-01-12" not in [w["week_end_date"] for w in evidence[0]["weeks"]]
    assert len(evidence[0]["weeks"]) == 5
    assert list(out.week_end_date.drop_duplicates()) == list(
        pd.date_range("2011-02-16", periods=13, freq="7D")
    )


def week_str(k: int) -> str:
    return week(k).strftime("%Y-%m-%d")


def test_baseline_uses_most_recent_n_non_promo_weeks(monkeypatch):
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 3)
    rows = frame(
        [
            chain_row(1, -6, 1000),  # older than the 3 most recent non-promo weeks
            chain_row(1, -5, 50),
            chain_row(1, -4, 40),
            chain_row(1, -3, 999, feature=0.8),  # promo: skipped, does not count toward N
            chain_row(1, -2, 10),
            chain_row(1, -1, 500, tpr=0.5),  # promo
            chain_row(1, 0, 30),
        ]
    )
    out, evidence = fc.forecast(rows, [1], AS_OF)
    # most recent 3 non-promo: weeks 0, -2, -4 -> 30, 10, 40 -> median 30
    assert (out.retailer_forecast == 30.0).all()
    assert evidence == [
        {
            "upc": 1,
            "baseline_units": 30.0,
            "weeks": [
                {"week_end_date": week_str(-4), "units": 40},
                {"week_end_date": week_str(-2), "units": 10},
                {"week_end_date": week_str(0), "units": 30},
            ],
        }
    ]


def test_baseline_even_n_takes_mean_of_middle_two(monkeypatch):
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 8)
    rows = frame([chain_row(1, -k, 10 * (k + 1)) for k in range(10)])
    _, evidence = fc.forecast(rows, [1], AS_OF)
    # weeks -7..0 -> units 80,70,...,10 -> median (40 + 50) / 2
    assert evidence[0]["baseline_units"] == 45.0
    assert [w["week_end_date"] for w in evidence[0]["weeks"]] == [week_str(-k) for k in range(7, -1, -1)]


def test_fewer_than_n_non_promo_weeks_uses_all_of_them(monkeypatch):
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 5)
    rows = frame(
        [chain_row(1, -3, 10), chain_row(1, -2, 70, display=0.9), chain_row(1, -1, 20), chain_row(1, 0, 60)]
    )
    _, evidence = fc.forecast(rows, [1], AS_OF)
    assert evidence[0]["baseline_units"] == 20.0
    assert [w["week_end_date"] for w in evidence[0]["weeks"]] == [week_str(-3), week_str(-1), week_str(0)]


def test_zero_non_promo_weeks_falls_back_to_all_window_weeks(monkeypatch):
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 3)
    rows = frame([chain_row(1, -k, 10 * (k + 1), feature=1.0) for k in range(5)] + [chain_row(1, -13, 5)])
    _, evidence = fc.forecast(rows, [1], AS_OF)
    assert evidence[0]["baseline_units"] == 30.0
    assert [w["week_end_date"] for w in evidence[0]["weeks"]] == [week_str(-k) for k in range(4, -1, -1)]


def test_n_limit_applies_after_window_and_as_of_filters(monkeypatch):
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 3)
    # Week -1 suppressed by ① (absent); weeks after AS_OF and before the window are ignored.
    rows = frame(
        [
            chain_row(1, 1, 1000),
            chain_row(1, 2, 1000),
            chain_row(1, 0, 10),
            chain_row(1, -2, 20),
            chain_row(1, -3, 90),
            chain_row(1, -4, 1000),
            chain_row(1, -13, 1000),
        ]
    )
    _, evidence = fc.forecast(rows, [1], AS_OF)
    assert evidence[0]["baseline_units"] == 20.0
    assert [w["week_end_date"] for w in evidence[0]["weeks"]] == [week_str(-3), week_str(-2), week_str(0)]


def test_monkeypatching_baseline_weeks_changes_output(monkeypatch):
    rows = frame([chain_row(1, -k, 100 if k >= 3 else 10) for k in range(13)])
    out13, ev13 = fc.forecast(rows, [1], AS_OF)
    assert ev13[0]["baseline_units"] == 100.0 and len(ev13[0]["weeks"]) == 13
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 3)
    out3, ev3 = fc.forecast(rows, [1], AS_OF)
    assert ev3[0]["baseline_units"] == 10.0 and len(ev3[0]["weeks"]) == 3
    assert (out3.retailer_forecast == 10.0).all() and (out13.retailer_forecast == 100.0).all()


# Level blend: baseline = LEVEL_WEIGHT * L + (1 - LEVEL_WEIGHT) * M, where L is the most
# recent non-promo window week whose previous week is not a promo week.


def weeks_of(evidence_entry):
    return [w["week_end_date"] for w in evidence_entry["weeks"]]


def test_level_blend_uses_most_recent_non_promo_week(monkeypatch):
    monkeypatch.setattr(fc, "LEVEL_WEIGHT", 0.5)
    rows = frame(
        [
            chain_row(1, -4, 100),
            chain_row(1, -3, 80),
            chain_row(1, -2, 500, feature=0.9),
            chain_row(1, -1, 300),  # right after a promo: not the level week
            chain_row(1, 0, 120),  # previous week -1 is not promo: level week
        ]
    )
    out, evidence = fc.forecast(rows, [1], AS_OF)
    # M = median(100, 80, 300, 120) = 110; L = 120; 0.5 * 120 + 0.5 * 110 = 115
    assert evidence == [
        {
            "upc": 1,
            "baseline_units": 115.0,
            "weeks": [
                {"week_end_date": week_str(-4), "units": 100},
                {"week_end_date": week_str(-3), "units": 80},
                {"week_end_date": week_str(-1), "units": 300},
                {"week_end_date": week_str(0), "units": 120},
            ],
        }
    ]
    assert len(out) == 13
    assert list(out.week_end_date) == [week(k) for k in range(1, 14)]
    assert (out.retailer_forecast == 115.0).all()


def test_level_week_skips_week_right_after_promo(monkeypatch):
    monkeypatch.setattr(fc, "LEVEL_WEIGHT", 0.25)
    rows = frame(
        [chain_row(1, -3, 100), chain_row(1, -2, 40), chain_row(1, -1, 500, tpr=0.5), chain_row(1, 0, 300)]
    )
    out, evidence = fc.forecast(rows, [1], AS_OF)
    # M = median(100, 40, 300) = 100; week 0 follows a promo, so L = week -2 = 40
    # 0.25 * 40 + 0.75 * 100 = 85
    assert evidence[0]["baseline_units"] == 85.0
    assert weeks_of(evidence[0]) == [week_str(-3), week_str(-2), week_str(0)]
    assert (out.retailer_forecast == 85.0).all()


@pytest.mark.parametrize(("outside_promo", "expected"), [(True, 45.0), (False, 60.0)])
def test_previous_week_outside_window_is_judged_from_chain_rows(monkeypatch, outside_promo, expected):
    monkeypatch.setattr(fc, "LEVEL_WEIGHT", 1.0)
    rows = frame(
        [
            chain_row(1, -13, 999, feature=1.0 if outside_promo else 0.0),  # outside the window
            chain_row(1, -12, 60),
            chain_row(1, -11, 900, display=0.7),
            chain_row(1, -10, 30),  # right after a promo
        ]
    )
    out, evidence = fc.forecast(rows, [1], AS_OF)
    # M = median(60, 30) = 45. Week -12 is the level week only when week -13 is not promo;
    # with LEVEL_WEIGHT = 1 the baseline is then L = 60, otherwise there is no L and it stays M.
    assert evidence[0]["baseline_units"] == expected
    assert weeks_of(evidence[0]) == [week_str(-12), week_str(-10)]
    assert (out.retailer_forecast == expected).all()


def test_missing_previous_week_row_counts_as_not_promo(monkeypatch):
    monkeypatch.setattr(fc, "LEVEL_WEIGHT", 0.5)
    # Week -1 has no row (suppressed by ① or no sales): week 0 is still a level week.
    rows = frame([chain_row(1, -3, 500, feature=0.6), chain_row(1, -2, 40), chain_row(1, 0, 70)])
    _, evidence = fc.forecast(rows, [1], AS_OF)
    # M = median(40, 70) = 55; L = 70; 0.5 * 70 + 0.5 * 55 = 62.5
    assert evidence[0]["baseline_units"] == 62.5
    assert weeks_of(evidence[0]) == [week_str(-2), week_str(0)]


def test_evidence_weeks_are_median_weeks_plus_level_week(monkeypatch):
    monkeypatch.setattr(fc, "BASELINE_WEEKS", 2)
    rows = frame(
        [
            chain_row(1, -5, 10),
            chain_row(1, -4, 20),
            chain_row(1, -3, 900, feature=1.0),
            chain_row(1, -2, 50),  # right after a promo
            chain_row(1, -1, 800, tpr=0.8),
            chain_row(1, 0, 60),  # right after a promo
        ]
    )
    _, off = fc.forecast(rows, [1], AS_OF)
    # M uses the 2 most recent non-promo weeks -2, 0 -> 55; no blend at LEVEL_WEIGHT = 0
    assert off[0]["baseline_units"] == 55.0
    assert weeks_of(off[0]) == [week_str(-2), week_str(0)]

    monkeypatch.setattr(fc, "LEVEL_WEIGHT", 0.5)
    out, on = fc.forecast(rows, [1], AS_OF)
    # L = week -4 (20): weeks 0 and -2 follow promos. 0.5 * 20 + 0.5 * 55 = 37.5
    assert on == [
        {
            "upc": 1,
            "baseline_units": 37.5,
            "weeks": [
                {"week_end_date": week_str(-4), "units": 20},
                {"week_end_date": week_str(-2), "units": 50},
                {"week_end_date": week_str(0), "units": 60},
            ],
        }
    ]
    assert (out.retailer_forecast == 37.5).all()


def test_no_blend_when_every_window_week_is_promo(monkeypatch):
    monkeypatch.setattr(fc, "LEVEL_WEIGHT", 1.0)
    rows = frame([chain_row(1, -2, 10, feature=1.0), chain_row(1, -1, 30, display=0.6), chain_row(1, 0, 20, tpr=0.7)])
    out, evidence = fc.forecast(rows, [1], AS_OF)
    assert evidence[0]["baseline_units"] == 20.0
    assert [w["units"] for w in evidence[0]["weeks"]] == [10, 30, 20]
    assert (out.retailer_forecast == 20.0).all()


def test_no_blend_when_every_non_promo_week_follows_a_promo(monkeypatch):
    monkeypatch.setattr(fc, "LEVEL_WEIGHT", 1.0)
    rows = frame(
        [
            chain_row(1, -3, 700, feature=0.8),
            chain_row(1, -2, 30),
            chain_row(1, -1, 600, tpr=0.9),
            chain_row(1, 0, 50),
        ]
    )
    _, evidence = fc.forecast(rows, [1], AS_OF)
    assert evidence[0]["baseline_units"] == 40.0  # M = median(30, 50); no L
    assert weeks_of(evidence[0]) == [week_str(-2), week_str(0)]


def test_level_weight_is_read_at_call_time(monkeypatch):
    rows = frame([chain_row(1, -2, 10), chain_row(1, -1, 20), chain_row(1, 0, 90)])
    _, before = fc.forecast(rows, [1], AS_OF)
    assert before[0]["baseline_units"] == 20.0
    monkeypatch.setattr(fc, "LEVEL_WEIGHT", 0.5)
    _, after = fc.forecast(rows, [1], AS_OF)
    assert after[0]["baseline_units"] == 55.0  # 0.5 * 90 + 0.5 * 20
    assert weeks_of(after[0]) == weeks_of(before[0])


def test_level_weight_default_is_in_range():
    assert 0.0 <= fc.LEVEL_WEIGHT <= 1.0
