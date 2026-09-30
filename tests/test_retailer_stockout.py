"""Retailer stockout estimate: hand-computed cases on small gapped POS frames built here
(the conftest POS has no gaps)."""

import pandas as pd

from cpfr.retailer import stockout
from cpfr.retailer.store import POS_COLUMNS

W0 = pd.Timestamp("2020-01-04")
COLUMNS = ["store_num", "upc", "week_end_date", "weeks_missing", "baseline", "chain_ratio", "estimate"]


def week(k: int) -> pd.Timestamp:
    return W0 + pd.Timedelta(days=7 * k)


def row(store, upc, k, units, feature=0, display=0, tpr=0):
    return {
        "store_num": store,
        "upc": upc,
        "week_end_date": week(k),
        "units": units,
        "spend": float(units),
        "price": 1.0,
        "base_price": 1.0,
        "feature": feature,
        "display": display,
        "tpr_only": tpr,
        "segment": "MAINSTREAM",
        "manufacturer": "KELLOGG",
        "category": "CEREAL",
    }


def pos(rows):
    return pd.DataFrame(rows, columns=list(POS_COLUMNS))


def cells(result):
    return {(int(r.store_num), int(r.upc), r.week_end_date, int(r.weeks_missing)) for r in result.itertuples()}


def only(result, store, upc, k):
    hit = result[(result.store_num == store) & (result.upc == upc) & (result.week_end_date == week(k))]
    assert len(hit) == 1
    return hit.iloc[0]


def test_max_gap_constant():
    assert stockout.MAX_GAP_WEEKS == 4


def test_candidates_are_first_four_empty_weeks_after_a_row():
    rows = [row(1, 10, k, 10) for k in (0, 1, 2, 9)]
    # Store 2 starts selling at week 5: its earlier weeks have no previous row, so no candidates.
    rows += [row(2, 10, k, 10) for k in range(5, 13)]
    result = stockout.estimate(pos(rows), [10], week(12))
    expected = {(1, 10, week(k), m) for k, m in [(3, 1), (4, 2), (5, 3), (6, 4), (10, 1), (11, 2), (12, 3)]}
    assert cells(result) == expected


def test_long_gap_only_first_four_weeks():
    rows = [row(1, 10, 0, 5), row(1, 10, 26, 5)]
    result = stockout.estimate(pos(rows), [10], week(30))
    expected = {(1, 10, week(k), m) for k, m in [(1, 1), (2, 2), (3, 3), (4, 4), (27, 1), (28, 2), (29, 3), (30, 4)]}
    assert cells(result) == expected


def test_baseline_uses_non_promo_rows_in_window_with_both_edges():
    rows = [
        row(1, 10, 6, 1000),  # w - 98 days: outside the window
        row(1, 10, 7, 2),  # w - 91 days: inside
        row(1, 10, 8, 100, feature=1),  # promotion row: skipped while non-promo rows exist
        row(1, 10, 15, 4),
        row(1, 10, 19, 6),  # w - 7 days: inside
    ]
    got = only(stockout.estimate(pos(rows), [10], week(20)), 1, 10, 20)
    assert got.weeks_missing == 1
    assert got.baseline == 4.0
    assert got.chain_ratio == 1.0  # no other store sold upc 10 in week 20
    assert got.estimate == 4.0


def test_baseline_all_promo_uses_whole_window_median():
    rows = [row(1, 10, 17, 3, display=1), row(1, 10, 18, 9, tpr=1), row(1, 10, 19, 5, feature=1)]
    got = only(stockout.estimate(pos(rows), [10], week(20)), 1, 10, 20)
    assert got.baseline == 5.0
    assert got.estimate == 5.0


def chain_rows():
    return [
        row(1, 10, 19, 4),  # store 1 stops after week 19 -> candidate at week 20, baseline 4
        row(2, 10, 18, 10),
        row(2, 10, 19, 20),
        row(2, 10, 20, 45),  # baseline median(10, 20) = 15
        row(3, 10, 19, 5, feature=1),
        row(3, 10, 20, 5),  # baseline 5 (all window rows are promotion rows)
        row(4, 10, 20, 999),  # no window rows -> null baseline -> left out of the ratio
        row(2, 11, 19, 1),
        row(2, 11, 20, 1000),  # another UPC, not requested
    ]


def test_chain_ratio_hand_computed():
    result = stockout.estimate(pos(chain_rows()), [10], week(20))
    assert cells(result) == {(1, 10, week(20), 1)}
    got = result.iloc[0]
    assert got.baseline == 4.0
    assert got.chain_ratio == (45 + 5) / (15 + 5)
    assert got.estimate == 4.0 * 2.5


def test_chain_ratio_is_one_when_baseline_sum_is_zero():
    rows = [row(1, 10, 19, 4), row(2, 10, 19, 0), row(2, 10, 20, 7)]
    got = only(stockout.estimate(pos(rows), [10], week(20)), 1, 10, 20)
    assert got.chain_ratio == 1.0
    assert got.estimate == 4.0


def test_rows_after_the_cell_do_not_change_it():
    base = stockout.estimate(pos(chain_rows()), [10], week(20))
    later = chain_rows() + [
        row(1, 10, 21, 50),  # store 1 sells again later
        row(2, 10, 21, 1),
        row(3, 10, 22, 900),
        row(5, 10, 21, 7),
    ]
    # Rows after as_of are ignored entirely.
    pd.testing.assert_frame_equal(stockout.estimate(pos(later), [10], week(20)), base)
    # With a later as_of, the week-20 cell is unchanged.
    wide = stockout.estimate(pos(later), [10], week(30))
    pd.testing.assert_series_equal(
        only(wide, 1, 10, 20)[COLUMNS], base.iloc[0][COLUMNS], check_names=False
    )


def test_duplicate_store_rows_count_once():
    rows = [
        row(1, 10, 19, 4),
        row(2, 10, 19, 10),
        row(2, 10, 20, 30),
        row(1, 10, 19, 1000),  # duplicates of (store, upc, week): only the first row counts
        row(2, 10, 19, 1000),
        row(2, 10, 20, 1000),
    ]
    got = only(stockout.estimate(pos(rows), [10], week(20)), 1, 10, 20)
    assert got.baseline == 4.0
    assert got.chain_ratio == 3.0
    assert got.estimate == 12.0


def test_columns_sort_and_dtypes():
    rows = [row(s, u, k, 5) for s in (2, 1) for u in (11, 10) for k in (0, 1)]
    result = stockout.estimate(pos(rows), [11, 10], week(3))
    assert list(result.columns) == COLUMNS
    keys = list(zip(result.upc, result.week_end_date, result.store_num))
    assert keys == sorted(keys)
    assert len(result) == 8  # 2 stores x 2 upcs x weeks 2, 3
    assert result.weeks_missing.dtype.kind == "i"
    assert set(result.weeks_missing) == {1, 2}
    for col in ("baseline", "chain_ratio", "estimate"):
        assert result[col].dtype.kind == "f"
    # every store is out in weeks 2 and 3, so no other store sold: chain ratio falls back to 1.0
    assert (result.chain_ratio == 1.0).all()


def test_empty_results():
    no_gap = [row(1, 10, k, 5) for k in range(4)]
    for frame, upcs in [(pos(no_gap), [10]), (pos(no_gap), [99]), (pos([]), [10])]:
        result = stockout.estimate(frame, upcs, week(3))
        assert result.empty
        assert list(result.columns) == COLUMNS
