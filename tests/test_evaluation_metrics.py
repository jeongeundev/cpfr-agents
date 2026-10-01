from datetime import date

import pandas as pd
import pytest

from cpfr.evaluation.metrics import (
    DEV_END,
    actual_at,
    actuals,
    is_promo,
    origins,
    promo_kind,
    score,
    shipment_rounding,
)

FIRST = pd.Timestamp("2009-01-14")


def week(i: int) -> pd.Timestamp:
    return FIRST + pd.Timedelta(days=7 * i)


def pos_with_weeks(n: int) -> pd.DataFrame:
    return pd.DataFrame({"week_end_date": [week(i) for i in range(n)], "store_num": 1, "upc": 1, "units": 1})


# --- origins ---------------------------------------------------------------


def test_origins_steps_back_13_weeks_and_includes_the_84_day_boundary():
    # 39 weeks: holdout starts at week 26, latest origin = week 25; 25 - 13 = 12 = first + 84 days.
    got = origins(pos_with_weeks(39))
    assert got == [week(12).date(), week(25).date()]
    assert all(type(t) is date for t in got)
    assert week(12) - FIRST == pd.Timedelta(days=84)


def test_origins_excludes_origin_one_week_before_the_boundary():
    # 38 weeks: latest = week 24, next = week 11 < first + 84 days.
    assert origins(pos_with_weeks(38)) == [week(24).date()]


def test_origins_latest_is_one_week_before_holdout():
    assert origins(pos_with_weeks(26)) == [week(12).date()]


def test_origins_empty_when_too_few_weeks():
    assert origins(pos_with_weeks(25)) == []
    assert origins(pos_with_weeks(13)) == []
    assert origins(pos_with_weeks(5)) == []  # split raises IndexError


# --- actuals ---------------------------------------------------------------


def test_actuals_sums_stores_and_missing_lookup_is_zero():
    pos = pd.DataFrame(
        {
            "week_end_date": [week(0), week(0), week(0), week(1)],
            "store_num": [1, 2, 1, 1],
            "upc": [1, 1, 2, 2],
            "units": [3, 4, 50, 60],
        }
    )
    got = actuals(pos, [1])
    assert list(got.columns) == ["upc", "week_end_date", "actual"]
    assert got.to_dict("records") == [{"upc": 1, "week_end_date": week(0), "actual": 7}]

    keys = pd.DataFrame({"upc": [1, 1, 3], "week_end_date": [week(0), week(1), week(0)]})
    assert actual_at(got, keys).tolist() == [7, 0, 0]


# --- promo cells -----------------------------------------------------------


def test_is_promo_uses_threshold_inclusive_and_missing_row_is_false():
    plan = pd.DataFrame(
        {
            "upc": [1, 1, 2],
            "week_end_date": [week(0), week(1), week(0)],
            "feature_share": [0.5, 0.2, 0.0],
            "display_share": [0.0, 0.49, 0.1],
            "tpr_share": [0.1, 0.3, 0.9],
        }
    )
    cells = pd.DataFrame({"upc": [1, 1, 2, 1], "week_end_date": [week(0), week(1), week(0), week(2)]})
    assert is_promo(plan, cells).tolist() == [True, False, True, False]


def test_promo_kind_hand_examples_with_exact_threshold_and_missing_row():
    plan = pd.DataFrame(
        {
            "upc": [1, 1, 1, 1, 1, 1, 1, 2],
            "week_end_date": [week(i) for i in range(7)] + [week(0)],
            "feature_share": [0.5, 0.5, 0.49, 0.0, 0.2, 0.49, 0.0, 0.9],
            "display_share": [0.5, 0.49, 0.5, 0.0, 0.3, 0.49, 0.0, 0.0],
            "tpr_share": [0.0, 0.0, 0.0, 0.5, 0.49, 0.9, 0.0, 0.0],
        }
    )
    # week 7 for upc 1 and week 1 for upc 2 have no plan row.
    cells = pd.DataFrame(
        {
            "upc": [1, 1, 1, 1, 1, 1, 1, 1, 2, 2],
            "week_end_date": [*(week(i) for i in range(8)), week(0), week(1)],
        }
    )
    got = promo_kind(plan, cells)
    assert got.tolist() == ["both", "feature", "display", "price", "none", "price", "none", "none", "feature", "none"]
    assert ((got != "none") == is_promo(plan, cells)).all()


def test_promo_kind_empty_cells():
    plan = pd.DataFrame(
        {"upc": [1], "week_end_date": [week(0)], "feature_share": [1.0], "display_share": [0.0], "tpr_share": [0.0]}
    )
    assert promo_kind(plan, pd.DataFrame({"upc": [], "week_end_date": []})).tolist() == []


# --- score -----------------------------------------------------------------


def cell(as_of, actual, r, m, c, naive, source, promo, kind=None):
    return {
        "as_of": as_of,
        "upc": 1,
        "week_end_date": "2011-01-12",
        "actual": actual,
        "retailer": r,
        "manufacturer": m,
        "consensus": c,
        "naive": naive,
        "source": source,
        "flagged": False,
        "promo": promo,
        "promo_kind": kind or ("price" if promo else "none"),
    }


CELLS = pd.DataFrame(
    [
        cell("2011-01-05", 10, 12.0, 8.0, 10.0, 5, "average", False),
        cell("2011-01-05", 30, 20.0, 36.0, 36.0, 5, "manufacturer", True),
        cell("2011-04-06", 0, 4.0, 0.0, 2.0, 0, "average", False),
        cell("2011-07-06", 100, 110.0, 90.0, 100.0, 50, "average", False),
    ]
)


def test_score_overall_is_pooled_hand_calc():
    overall = score(CELLS)["overall"]
    assert overall["cells"] == 4
    assert overall["retailer"] == {"wape": pytest.approx(26 / 140), "bias": pytest.approx(6 / 140)}
    assert overall["manufacturer"] == {"wape": pytest.approx(18 / 140), "bias": pytest.approx(-6 / 140)}
    assert overall["consensus"] == {"wape": pytest.approx(8 / 140), "bias": pytest.approx(8 / 140)}
    assert overall["naive"] == {"wape": pytest.approx(80 / 140), "bias": pytest.approx(-80 / 140)}


def test_score_pooled_differs_from_mean_of_origins():
    got = score(CELLS)
    by_origin = got["by_origin"]
    assert set(by_origin) == {"2011-01-05", "2011-04-06", "2011-07-06"}
    assert by_origin["2011-01-05"]["retailer"]["wape"] == pytest.approx(0.3)
    assert by_origin["2011-07-06"]["retailer"]["wape"] == pytest.approx(0.1)
    mean = (0.3 + 0.1) / 2
    assert got["overall"]["retailer"]["wape"] != pytest.approx(mean)


def test_score_zero_actual_group_is_null():
    b = score(CELLS)["by_origin"]["2011-04-06"]
    assert b["cells"] == 1
    for f in ["retailer", "manufacturer", "consensus", "naive"]:
        assert b[f] == {"wape": None, "bias": None}


def test_score_promo_and_source_groups_keep_empty_keys():
    got = score(CELLS)
    assert set(got) == {"overall", "by_promo", "by_source", "by_origin", "by_period", "by_promo_kind"}
    assert got["by_promo"]["promo"]["cells"] == 1
    assert got["by_promo"]["promo"]["retailer"] == {"wape": pytest.approx(10 / 30), "bias": pytest.approx(-10 / 30)}
    assert got["by_promo"]["non_promo"]["cells"] == 3
    assert got["by_promo"]["non_promo"]["retailer"] == {
        "wape": pytest.approx(16 / 110),
        "bias": pytest.approx(16 / 110),
    }
    assert set(got["by_source"]) == {"average", "manufacturer", "retailer"}
    assert got["by_source"]["average"]["cells"] == 3
    assert got["by_source"]["manufacturer"]["cells"] == 1
    assert got["by_source"]["retailer"] == {
        "cells": 0,
        **{f: {"wape": None, "bias": None} for f in ["retailer", "manufacturer", "consensus", "naive"]},
    }


def test_score_empty_input():
    got = score(CELLS.iloc[0:0])
    assert got["overall"]["cells"] == 0
    assert got["overall"]["consensus"] == {"wape": None, "bias": None}
    assert set(got["by_promo"]) == {"promo", "non_promo"}
    assert got["by_origin"] == {}


def test_score_by_period_splits_at_dev_end_inclusive():
    assert DEV_END == date(2010, 12, 31)
    cells = pd.DataFrame(
        [
            cell("2010-12-31", 10, 12.0, 8.0, 10.0, 5, "average", False),
            cell("2010-10-06", 30, 20.0, 36.0, 36.0, 5, "manufacturer", True),
            cell("2011-01-01", 100, 110.0, 90.0, 100.0, 50, "average", False),
        ]
    )
    got = score(cells)["by_period"]
    assert set(got) == {"dev", "test"}
    assert got["dev"]["cells"] == 2
    assert got["dev"]["retailer"] == {"wape": pytest.approx(12 / 40), "bias": pytest.approx(-8 / 40)}
    assert got["test"]["cells"] == 1
    assert got["test"]["manufacturer"] == {"wape": pytest.approx(0.1), "bias": pytest.approx(-0.1)}


def test_score_by_period_keeps_empty_keys():
    got = score(CELLS)["by_period"]  # every CELLS origin is after DEV_END
    assert got["test"]["cells"] == 4
    assert got["dev"] == {
        "cells": 0,
        **{f: {"wape": None, "bias": None} for f in ["retailer", "manufacturer", "consensus", "naive"]},
    }
    empty = score(CELLS.iloc[0:0])["by_period"]
    assert empty["dev"]["cells"] == 0 and empty["test"]["cells"] == 0


KINDS = {"both", "display", "feature", "price", "none"}
EMPTY = {"cells": 0, **{f: {"wape": None, "bias": None} for f in ["retailer", "manufacturer", "consensus", "naive"]}}


def test_score_by_promo_kind_splits_kind_and_period():
    cells = pd.DataFrame(
        [
            cell("2010-12-31", 10, 12.0, 8.0, 10.0, 5, "average", True, "feature"),
            cell("2010-10-06", 30, 20.0, 36.0, 36.0, 5, "manufacturer", True, "feature"),
            cell("2011-01-01", 100, 110.0, 90.0, 100.0, 50, "average", True, "feature"),
            cell("2011-01-01", 40, 44.0, 40.0, 42.0, 20, "average", True, "both"),
            cell("2010-12-31", 50, 45.0, 50.0, 50.0, 25, "average", False, "none"),
        ]
    )
    got = score(cells)["by_promo_kind"]
    assert set(got) == KINDS
    assert all(set(v) == {"overall", "dev", "test"} for v in got.values())
    feature = got["feature"]
    assert feature["overall"]["cells"] == 3
    assert feature["overall"]["retailer"] == {"wape": pytest.approx(22 / 140), "bias": pytest.approx(2 / 140)}
    assert feature["dev"]["cells"] == 2  # 2010-12-31 is dev (inclusive)
    assert feature["dev"]["retailer"] == {"wape": pytest.approx(12 / 40), "bias": pytest.approx(-8 / 40)}
    assert feature["test"]["cells"] == 1
    assert feature["test"]["manufacturer"] == {"wape": pytest.approx(0.1), "bias": pytest.approx(-0.1)}
    assert got["both"]["overall"]["retailer"] == {"wape": pytest.approx(0.1), "bias": pytest.approx(0.1)}
    assert got["both"]["dev"] == EMPTY and got["both"]["test"]["cells"] == 1
    assert got["none"]["dev"]["retailer"] == {"wape": pytest.approx(0.1), "bias": pytest.approx(-0.1)}
    assert got["none"]["test"] == EMPTY
    for k in ("display", "price"):
        assert got[k] == {"overall": EMPTY, "dev": EMPTY, "test": EMPTY}


def test_score_by_promo_kind_keeps_empty_keys_on_empty_input():
    got = score(CELLS.iloc[0:0])["by_promo_kind"]
    assert got == {k: {"overall": EMPTY, "dev": EMPTY, "test": EMPTY} for k in KINDS}


def test_score_requires_promo_kind_column():
    with pytest.raises(KeyError):
        score(CELLS.drop(columns="promo_kind"))


def test_score_values_are_plain_python():
    overall = score(CELLS)["overall"]
    assert type(overall["cells"]) is int
    assert type(overall["retailer"]["wape"]) is float


# --- shipment rounding -----------------------------------------------------


def test_shipment_rounding_hand_calc():
    actual = pd.DataFrame({"upc": [1, 1, 1], "week_end_date": [week(0), week(1), week(3)], "actual": [10, 25, 7]})
    shipments = pd.DataFrame(
        {
            "upc": [1, 1, 1, 9],
            "week_end_date": [week(1), week(2), week(3), week(1)],
            "cases": [1, 3, 1, 4],
            "units": [12, 36, 12, 48],
        }
    )
    # pairs: (w0: 12-10), (w1: 36-25), (w2 no sales row -> 0: 12-0); w3 sales has no w4 shipment; upc 9 not scored.
    got = shipment_rounding(shipments, actual)
    assert got == {"mean_units_per_week": pytest.approx(25 / 3), "relative": pytest.approx(25 / 35), "pairs": 3}
    assert type(got["mean_units_per_week"]) is float and type(got["pairs"]) is int


def test_shipment_rounding_no_pairs_is_null():
    actual = pd.DataFrame({"upc": [1], "week_end_date": [week(0)], "actual": [10]})
    shipments = pd.DataFrame({"upc": [9], "week_end_date": [week(1)], "cases": [1], "units": [12]})
    assert shipment_rounding(shipments, actual) == {"mean_units_per_week": None, "relative": None, "pairs": 0}


def test_shipment_rounding_zero_actual_sum():
    actual = pd.DataFrame({"upc": [1], "week_end_date": [week(0)], "actual": [0]})
    shipments = pd.DataFrame({"upc": [1], "week_end_date": [week(1)], "cases": [0], "units": [0]})
    assert shipment_rounding(shipments, actual) == {"mean_units_per_week": 0.0, "relative": None, "pairs": 1}
