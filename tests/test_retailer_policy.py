"""Export policy: judgment order, suppression and dominance on hand-built synthetic frames."""

import itertools

import numpy as np
import pandas as pd
import pytest

from cpfr.retailer import policy
from cpfr.retailer.policy import (
    CATEGORY,
    OWN_CHAIN,
    OWN_SEGMENT,
    OWN_STORE,
    compute,
    decide,
)

ME = "ACME"
W1, W2, W3, W4, W5, W6, W7 = pd.date_range("2020-01-05", periods=7, freq="7D")

PRODUCTS = pd.DataFrame(
    {
        "upc": [1, 2, 3, 4, 5, 6, 7, 8, 9],
        "description": [f"item {i}" for i in range(1, 10)],
        "manufacturer": ["ACME", "ACME", "RIVAL", "PRIVATE LABEL", "OTHERCO", "ACME", "THIRDCO", "PRIVATE LABEL", "RIVAL"],
        "category": ["CEREAL", "CEREAL", "CEREAL", "CEREAL", "SNACK", "PIZZA", "CEREAL", "CEREAL", "PIZZA"],
        "sub_category": ["x"] * 9,
        "product_size": ["1 OZ"] * 9,
    }
)
_MFR = dict(zip(PRODUCTS.upc, PRODUCTS.manufacturer))
_CAT = dict(zip(PRODUCTS.upc, PRODUCTS.category))
_SEG_BASE = {"A": 100, "B": 200, "C": 300, "D": 400, "Alpha": 500, "Beta": 600, "Zeta": 700}


def row(store, upc, week, units=1.0, spend=1.0, segment="A", base_price=1.0, feature=0, display=0, tpr=0, price=1.0):
    return {
        "store_num": store,
        "upc": upc,
        "week_end_date": week,
        "units": units,
        "spend": spend,
        "price": price,
        "base_price": base_price,
        "feature": feature,
        "display": display,
        "tpr_only": tpr,
        "segment": segment,
        "manufacturer": _MFR[upc],
        "category": _CAT[upc],
    }


def frame(rows):
    return pd.DataFrame(rows)


def cells(upc, week, counts):
    """One row per selling store; `counts` maps segment -> number of selling stores."""
    return [row(_SEG_BASE[seg] + i, upc, week, segment=seg) for seg, n in counts.items() for i in range(n)]


def mfr_rows(week, upc, units, spend, stores=5):
    """`stores` selling stores; the first carries all units/spend, the rest sell zero (exact sums)."""
    return [row(1000 + 10 * upc, upc, week, units=units, spend=spend)] + [
        row(1000 + 10 * upc + i, upc, week, units=0, spend=0) for i in range(1, stores)
    ]


# --- decide: judgment order ------------------------------------------------------------


def test_unknown_requester_denies_everything_first():
    for kind in [OWN_CHAIN, OWN_SEGMENT, OWN_STORE, CATEGORY]:
        assert decide("NOBODY", kind, {}, PRODUCTS) == ("deny", "unknown_requester")
    # Takes precedence over malformed args.
    assert decide("NOBODY", OWN_CHAIN, {"start": "bad"}, PRODUCTS) == ("deny", "unknown_requester")


@pytest.mark.parametrize(
    "kind,args",
    [
        (OWN_CHAIN, {"start": "2020/01/05"}),
        (OWN_CHAIN, {"end": "2020-13-01"}),
        (OWN_CHAIN, {"start": "20-01-05"}),
        (OWN_SEGMENT, {"start": "2020-02-01", "end": "2020-01-01"}),
        (OWN_CHAIN, {"upcs": ["abc"]}),
        (OWN_CHAIN, {"upcs": [1.5]}),
        (OWN_CHAIN, {"upcs": [True]}),
        (OWN_STORE, {"upcs": ["x", 3]}),  # malformed wins over not_own_product
        (CATEGORY, {"start": "yesterday", "category": "SNACK"}),  # malformed wins over not_own_category
        (CATEGORY, {"category": 5}),
    ],
)
def test_malformed_args_are_invalid_request(kind, args):
    assert decide(ME, kind, args, PRODUCTS) == ("deny", "invalid_request")


@pytest.mark.parametrize("upcs", [[3], [1, 3], ["1", 5], [999]])
@pytest.mark.parametrize("kind", [OWN_CHAIN, OWN_SEGMENT, OWN_STORE])
def test_any_non_own_upc_denies_whole_request(kind, upcs):
    assert decide(ME, kind, {"upcs": upcs}, PRODUCTS) == ("deny", "not_own_product")


@pytest.mark.parametrize("category", ["SNACK", "NOPE", "cereal"])
def test_non_own_category_is_denied(category):
    assert decide(ME, CATEGORY, {"category": category}, PRODUCTS) == ("deny", "not_own_category")


@pytest.mark.parametrize("args", [{}, {"upcs": []}, {"upcs": None}, {"upcs": [1, "2"]}])
def test_store_level_needs_approval(args):
    assert decide(ME, OWN_STORE, args, PRODUCTS) == ("needs_approval", "store_level_requires_approval")


@pytest.mark.parametrize(
    "kind,args",
    [
        (OWN_CHAIN, {}),
        (OWN_CHAIN, {"upcs": [1], "start": "2020-01-05", "end": "2020-01-05"}),
        (OWN_SEGMENT, {"upcs": ["2", 6]}),
        (OWN_SEGMENT, {"upcs": None, "start": None, "end": None}),
        (CATEGORY, {}),
        (CATEGORY, {"category": "PIZZA", "end": "2020-03-01"}),
    ],
)
def test_everything_else_is_allowed(kind, args):
    assert decide(ME, kind, args, PRODUCTS) == ("allow", "ok")


def test_decision_and_reason_value_sets():
    arg_cases = [{}, {"upcs": [1]}, {"upcs": [3]}, {"upcs": ["x"]}, {"category": "SNACK"}, {"start": "bad"}]
    for requester, kind, args in itertools.product(
        [ME, "RIVAL", "NOBODY"], [OWN_CHAIN, OWN_SEGMENT, OWN_STORE, CATEGORY], arg_cases
    ):
        decision, reason = decide(requester, kind, args, PRODUCTS)
        assert decision in policy.DECISIONS == {"allow", "deny", "needs_approval"}
        assert reason in policy.REASONS
        if decision == "allow":
            assert reason == "ok"
    assert policy.REASONS == {
        "ok",
        "unknown_requester",
        "invalid_request",
        "not_own_product",
        "not_own_category",
        "store_level_requires_approval",
    }


def test_compute_refuses_non_allowed_requests():
    pos = frame(cells(1, W1, {"A": 5}))
    with pytest.raises(ValueError):
        compute(ME, OWN_STORE, {}, PRODUCTS, pos)
    with pytest.raises(ValueError):
        compute(ME, OWN_CHAIN, {"upcs": [3]}, PRODUCTS, pos)


# --- ① chain weekly --------------------------------------------------------------------


def test_chain_values_match_hand_calculation():
    pos = frame(
        [
            row(1, 1, W1, units=2, spend=5.0, base_price=3.0, feature=1),
            row(2, 1, W1, units=3, spend=6.0, base_price=np.nan, display=1),
            row(3, 1, W1, units=0, spend=0.0, base_price=2.0, feature=1, tpr=1),
            row(4, 1, W1, units=4, spend=8.0, base_price=2.5),
            row(5, 1, W1, units=1, spend=1.0, base_price=1.5),
        ]
    )
    rows, cells_hidden, weeks_hidden = compute(ME, OWN_CHAIN, {}, PRODUCTS, pos)
    assert cells_hidden == 0 and weeks_hidden is None
    got = rows.iloc[0]
    assert len(rows) == 1 and got.upc == 1 and got.week_end_date == W1
    assert got.units == 10 and got.spend == 20.0
    assert got.avg_price == pytest.approx(2.0)
    assert got.avg_base_price == pytest.approx((3.0 + 2.0 + 2.5 + 1.5) / 4)  # NaN excluded
    assert got.feature_share == pytest.approx(2 / 5)
    assert got.display_share == pytest.approx(1 / 5)
    assert got.tpr_share == pytest.approx(1 / 5)


def test_chain_avg_price_is_null_when_no_units():
    pos = frame([row(i, 1, W1, units=0, spend=0.0) for i in range(5)])
    rows, _, _ = compute(ME, OWN_CHAIN, {}, PRODUCTS, pos)
    assert pd.isna(rows.avg_price.item())


def test_chain_hides_cells_under_five_selling_stores():
    pos = frame(
        [row(i, 1, W1) for i in range(5)]  # 5 stores -> shown
        + [row(i, 1, W2) for i in range(4)]  # 4 stores -> hidden
        + [row(i, 2, W1) for i in range(4)] + [row(9, 2, W1, units=0, spend=0.0)]  # zero-unit row counts
    )
    rows, hidden, _ = compute(ME, OWN_CHAIN, {}, PRODUCTS, pos)
    assert set(zip(rows.upc, rows.week_end_date)) == {(1, W1), (2, W1)}
    assert hidden == 1


def test_chain_defaults_to_all_own_upcs_and_filters_period():
    pos = frame(
        [row(i, u, w) for i in range(5) for u in [1, 2, 3, 6] for w in [W1, W2, W3]]
    )
    rows, _, _ = compute(ME, OWN_CHAIN, {"upcs": []}, PRODUCTS, pos)
    assert set(rows.upc) == {1, 2, 6}
    rows, _, _ = compute(ME, OWN_CHAIN, {"upcs": ["2"], "start": "2020-01-12", "end": "2020-01-12"}, PRODUCTS, pos)
    assert list(zip(rows.upc, rows.week_end_date)) == [(2, W2)]


# --- ② segment weekly ------------------------------------------------------------------


def seg_result(counts, upc=1, week=W1):
    rows, hidden, weeks = compute(ME, OWN_SEGMENT, {"upcs": [upc]}, PRODUCTS, frame(cells(upc, week, counts)))
    assert weeks is None
    return set(rows.segment), hidden


@pytest.mark.parametrize(
    "counts,shown,hidden",
    [
        ({"A": 5, "B": 6, "C": 7}, {"A", "B", "C"}, 0),
        ({"A": 3, "B": 6, "C": 7}, {"C"}, 2),  # one hidden cell -> hide the next smallest
        ({"A": 2, "B": 2, "C": 6, "D": 8}, {"D"}, 3),  # hidden sum 4 < 5 -> hide one more
        ({"A": 2, "B": 3, "C": 6}, {"C"}, 2),  # two hidden with sum exactly 5 -> stop
        ({"A": 3, "Zeta": 6, "Beta": 6}, {"Zeta"}, 2),  # tie -> segment name ascending
        ({"A": 3, "B": 4}, set(), 2),  # everything hidden
        ({"A": 2, "B": 2}, set(), 2),  # chain itself hidden -> all segments hidden
    ],
)
def test_segment_suppression(counts, shown, hidden):
    assert seg_result(counts) == (shown, hidden)


def test_segment_without_sales_is_not_a_cell():
    # Only A and B have rows; C is absent and must not absorb the complementary hide.
    pos = frame(cells(1, W1, {"A": 3, "B": 6}))
    rows, hidden, _ = compute(ME, OWN_SEGMENT, {}, PRODUCTS, pos)
    assert rows.empty and hidden == 2


def test_segment_values_and_columns():
    pos = frame(cells(1, W1, {"A": 5, "B": 5}))
    pos.loc[pos.segment == "A", "units"] = 2.0
    rows, _, _ = compute(ME, OWN_SEGMENT, {}, PRODUCTS, pos)
    a = rows[rows.segment == "A"].iloc[0]
    assert a.units == 10 and a.spend == 5
    assert list(rows.columns) == [
        "upc", "week_end_date", "segment", "units", "spend",
        "avg_price", "avg_base_price", "feature_share", "display_share", "tpr_share",
    ]


def test_segment_invariant_against_chain_totals():
    rng = np.random.default_rng(0)
    segs = ["A", "B", "C", "D"]
    rows = []
    for upc, week in itertools.product([1, 2, 6], [W1, W2, W3, W4, W5, W6, W7]):
        for seg in segs:
            for i in range(int(rng.integers(0, 9))):
                rows.append(row(_SEG_BASE[seg] + i, upc, week, segment=seg, units=float(rng.integers(0, 5))))
    pos = frame(rows)
    stores = pos.groupby(["upc", "week_end_date", "segment"]).store_num.nunique()
    chain, _, _ = compute(ME, OWN_CHAIN, {}, PRODUCTS, pos)
    seg, _, _ = compute(ME, OWN_SEGMENT, {}, PRODUCTS, pos)
    shown = seg.set_index(["upc", "week_end_date", "segment"]).index
    assert (stores.loc[shown] >= policy.K_MIN_STORES).all()
    for key in zip(chain.upc, chain.week_end_date):
        total = stores.loc[key].sum()
        disclosed = sum(stores.loc[k] for k in shown if k[:2] == key)
        rest = total - disclosed
        assert rest == 0 or rest >= policy.K_MIN_STORES
    # A chain cell that is hidden has every segment cell hidden too.
    chain_keys = set(zip(chain.upc, chain.week_end_date))
    assert {k[:2] for k in shown} <= chain_keys


# --- ④ category weekly -----------------------------------------------------------------


def cat_frame(week_rows):
    return frame([r for rs in week_rows for r in rs])


def test_category_values_match_hand_calculation():
    pos = cat_frame(
        [
            mfr_rows(W1, 1, 6, 12), mfr_rows(W1, 2, 4, 8),  # own: 10 / 20
            mfr_rows(W1, 3, 5, 10), mfr_rows(W1, 4, 5, 10), mfr_rows(W1, 7, 5, 10),
            mfr_rows(W1, 5, 100, 100),  # other category, ignored
        ]
    )
    rows, cells_hidden, weeks_hidden = compute(ME, CATEGORY, {"category": "CEREAL"}, PRODUCTS, pos)
    assert cells_hidden is None and weeks_hidden == 0
    got = rows.iloc[0]
    assert (got.category, got.week_end_date) == ("CEREAL", W1)
    assert got.category_units == 25 and got.category_spend == 50
    assert got.own_units_share == pytest.approx(0.4)
    assert got.own_spend_share == pytest.approx(0.4)
    assert list(rows.columns) == [
        "category", "week_end_date", "category_units", "category_spend", "own_units_share", "own_spend_share",
    ]


def test_category_dominance_rule():
    pos = cat_frame(
        [
            # W1 balanced -> shown (own 90% of the category does not matter)
            mfr_rows(W1, 1, 90, 90), mfr_rows(W1, 3, 5, 5), mfr_rows(W1, 4, 5, 5),
            # W2 units share 0.7 only -> hidden
            mfr_rows(W2, 3, 7, 4), mfr_rows(W2, 4, 3, 6),
            # W3 spend share 0.7 only -> hidden
            mfr_rows(W3, 3, 5, 7), mfr_rows(W3, 4, 5, 3),
            # W4 exactly 0.6 on both -> shown
            mfr_rows(W4, 3, 6, 6), mfr_rows(W4, 4, 4, 4),
            # W5 single competitor -> hidden
            mfr_rows(W5, 1, 5, 5), mfr_rows(W5, 3, 5, 5),
            # W6 competitor totals <= 0 -> hidden
            mfr_rows(W6, 1, 5, 5), mfr_rows(W6, 3, 0, 1), mfr_rows(W6, 4, 0, 1),
            # W7 competitor spend total negative, every share <= 0.6 -> hidden by the total rule alone
            mfr_rows(W7, 3, 5, -0.5), mfr_rows(W7, 4, 5, -0.5), mfr_rows(W7, 7, 5, 0),
        ]
    )
    rows, _, hidden = compute(ME, CATEGORY, {"category": "CEREAL"}, PRODUCTS, pos)
    assert list(rows.week_end_date) == [W1, W4]
    assert hidden == 5


def test_private_label_counts_as_one_manufacturer():
    # Two PRIVATE LABEL upcs (4, 8) at 35% each: 70% combined -> hidden.
    pos = cat_frame([mfr_rows(W1, 4, 35, 35), mfr_rows(W1, 8, 35, 35), mfr_rows(W1, 3, 30, 30)])
    rows, _, hidden = compute(ME, CATEGORY, {}, PRODUCTS, pos)
    assert rows.empty and hidden == 1


def test_category_share_is_null_when_total_not_positive():
    pos = cat_frame(
        [mfr_rows(W1, 1, 5, -10), mfr_rows(W1, 3, 5, 3), mfr_rows(W1, 4, 5, 3), mfr_rows(W1, 7, 5, 3)]
    )
    rows, _, _ = compute(ME, CATEGORY, {}, PRODUCTS, pos)
    got = rows.iloc[0]
    assert got.category_spend == -1 and pd.isna(got.own_spend_share)
    assert got.own_units_share == pytest.approx(0.25)


def test_category_default_is_each_own_category():
    pos = cat_frame(
        [
            mfr_rows(W1, 1, 1, 1), mfr_rows(W1, 3, 1, 1), mfr_rows(W1, 4, 1, 1),
            mfr_rows(W1, 6, 2, 2), mfr_rows(W1, 9, 1, 1),  # PIZZA: single competitor -> hidden
            mfr_rows(W2, 6, 2, 2),  # PIZZA W2: no competitor -> hidden
            mfr_rows(W1, 5, 1, 1),  # SNACK is not own
        ]
    )
    rows, _, hidden = compute(ME, CATEGORY, {}, PRODUCTS, pos)
    assert list(zip(rows.category, rows.week_end_date)) == [("CEREAL", W1)]
    assert hidden == 2
    rows, _, hidden = compute(ME, CATEGORY, {"category": "CEREAL", "start": "2020-01-12"}, PRODUCTS, pos)
    assert rows.empty and hidden == 0


def balanced_competitors(week):
    return mfr_rows(week, 3, 4, 4) + mfr_rows(week, 4, 3, 3) + mfr_rows(week, 7, 3, 3)


def test_category_hides_week_when_an_own_upc_has_few_selling_stores():
    # W2: own upc 2 sells in 4 stores -> ① hides (2, W2), so ④ must hide W2 too.
    pos = cat_frame(
        [
            mfr_rows(W1, 1, 6, 6), mfr_rows(W1, 2, 4, 4), balanced_competitors(W1),
            mfr_rows(W2, 1, 6, 6), mfr_rows(W2, 2, 4, 4, stores=4), balanced_competitors(W2),
            mfr_rows(W3, 1, 6, 6), balanced_competitors(W3),  # upc 2 not sold: not a cell
        ]
    )
    rows, _, hidden = compute(ME, CATEGORY, {"category": "CEREAL"}, PRODUCTS, pos)
    assert list(rows.week_end_date) == [W1, W3]
    assert hidden == 1


def test_category_week_hidden_by_both_rules_counts_once():
    pos = cat_frame(
        [
            mfr_rows(W1, 1, 6, 6), balanced_competitors(W1),
            # W2: single competitor (dominance) and own upc 1 in 2 stores
            mfr_rows(W2, 1, 6, 6, stores=2), mfr_rows(W2, 3, 5, 5),
        ]
    )
    rows, _, hidden = compute(ME, CATEGORY, {"category": "CEREAL"}, PRODUCTS, pos)
    assert list(rows.week_end_date) == [W1]
    assert hidden == 1


def test_category_own_total_equals_disclosed_chain_total():
    """④ own total − disclosed ① total = 0 in every disclosed ④ week, on units and spend."""
    rng = np.random.default_rng(7)
    rows = []
    for week in [W1, W2, W3, W4, W5, W6]:
        for upc in [1, 2]:
            n = int(rng.integers(1, 9))
            rows += [row(2000 + 10 * upc + i, upc, week, units=rng.integers(0, 5), spend=rng.uniform(0, 9))
                     for i in range(n)]
        rows += balanced_competitors(week)
    pos = frame(rows)
    cat, _, hidden = compute(ME, CATEGORY, {"category": "CEREAL"}, PRODUCTS, pos)
    chain, _, _ = compute(ME, OWN_CHAIN, {"upcs": [1, 2]}, PRODUCTS, pos)
    assert hidden > 0 and not cat.empty  # the seed exercises both outcomes
    disclosed = chain.groupby("week_end_date")[["units", "spend"]].sum()
    for got in cat.itertuples():
        week_total = disclosed.reindex([got.week_end_date], fill_value=0).iloc[0]
        assert got.own_units_share * got.category_units == pytest.approx(week_total.units)
        assert got.own_spend_share * got.category_spend == pytest.approx(week_total.spend)


# --- output restrictions and determinism -----------------------------------------------


def mixed_pos():
    return frame(
        cells(1, W1, {"A": 5, "B": 3, "C": 6}) + cells(2, W2, {"A": 4})
        + mfr_rows(W1, 3, 3, 3) + mfr_rows(W1, 4, 3, 3) + mfr_rows(W1, 7, 3, 3)
    ).assign(visits=1, hhs=1)


@pytest.mark.parametrize("kind", [OWN_CHAIN, OWN_SEGMENT, CATEGORY])
def test_no_visits_hhs_or_store_num_in_output(kind):
    rows, _, _ = compute(ME, kind, {}, PRODUCTS, mixed_pos())
    assert not rows.empty
    assert not {"visits", "hhs", "store_num", "manufacturer"} & set(rows.columns)


@pytest.mark.parametrize("kind", [OWN_CHAIN, OWN_SEGMENT, CATEGORY])
def test_compute_is_deterministic(kind):
    pos = mixed_pos()
    first = compute(ME, kind, {}, PRODUCTS, pos)
    shuffled = compute(ME, kind, {}, PRODUCTS, pos.sample(frac=1, random_state=3))
    pd.testing.assert_frame_equal(first[0], shuffled[0])
    assert first[1:] == shuffled[1:]


def test_requester_is_not_hardcoded():
    # Same data, other requester: RIVAL owns upc 3 and 9.
    pos = frame([row(i, 3, W1) for i in range(5)] + [row(i, 1, W1) for i in range(5)])
    rows, _, _ = compute("RIVAL", OWN_CHAIN, {}, PRODUCTS, pos)
    assert set(rows.upc) == {3}


# --- approved ③ store rows --------------------------------------------------------------

STORE_ROW_COLUMNS = ["store_num", "upc", "week_end_date", *policy.SALES_COLUMNS]


def test_store_rows_match_hand_calculation():
    pos = frame(
        [
            row(7, 1, W2, units=2, spend=5.0, base_price=3.0, feature=1),
            row(3, 1, W1, units=0, spend=0.0, base_price=np.nan, display=1, tpr=1),
            row(3, 2, W1, units=4, spend=8.0, base_price=2.5),
            row(3, 1, W2, units=3, spend=6.0, base_price=2.0),
            row(3, 3, W1, units=9, spend=9.0),  # competitor
        ]
    ).assign(visits=1, hhs=1)
    rows = policy.store_rows(ME, {}, PRODUCTS, pos)
    assert list(rows.columns) == STORE_ROW_COLUMNS
    assert list(zip(rows.store_num, rows.upc, rows.week_end_date)) == [(3, 1, W1), (3, 1, W2), (3, 2, W1), (7, 1, W2)]
    zero, second, other_upc, promo = (rows.iloc[i] for i in range(4))
    assert zero.units == 0 and zero.spend == 0.0
    assert pd.isna(zero.avg_price) and pd.isna(zero.avg_base_price)
    assert (zero.feature_share, zero.display_share, zero.tpr_share) == (0.0, 1.0, 1.0)
    assert second.avg_price == pytest.approx(2.0) and second.avg_base_price == 2.0
    assert other_upc.avg_price == pytest.approx(2.0) and other_upc.avg_base_price == 2.5
    assert promo.units == 2 and promo.spend == 5.0 and promo.avg_price == pytest.approx(2.5)
    assert promo.avg_base_price == 3.0
    assert (promo.feature_share, promo.display_share, promo.tpr_share) == (1.0, 0.0, 0.0)
    assert rows.feature_share.dtype == float


def test_store_rows_filter_upcs_and_period():
    pos = frame([row(s, u, w) for s in (1, 2) for u in (1, 2, 3) for w in (W1, W2, W3)])
    rows = policy.store_rows(ME, {"upcs": [2], "start": W2.strftime("%Y-%m-%d"), "end": W2.strftime("%Y-%m-%d")}, PRODUCTS, pos)
    assert list(zip(rows.store_num, rows.upc, rows.week_end_date)) == [(1, 2, W2), (2, 2, W2)]
    # One selling store is enough: no minimum-store rule for approved store rows.
    single = policy.store_rows(ME, {"upcs": [1]}, PRODUCTS, frame([row(9, 1, W1)]))
    assert len(single) == 1


def test_store_rows_refuse_requests_not_needing_approval():
    pos = frame([row(1, 1, W1)])
    for requester, args in (("NOBODY", {}), (ME, {"upcs": [3]}), (ME, {"start": "bad"})):
        with pytest.raises(ValueError):
            policy.store_rows(requester, args, PRODUCTS, pos)


def test_store_rows_are_deterministic():
    pos = frame([row(s, u, w, units=s + u) for s in (5, 1, 3) for u in (2, 1) for w in (W2, W1)])
    first = policy.store_rows(ME, {}, PRODUCTS, pos)
    shuffled = policy.store_rows(ME, {}, PRODUCTS, pos.sample(frac=1, random_state=1))
    pd.testing.assert_frame_equal(first, shuffled)
