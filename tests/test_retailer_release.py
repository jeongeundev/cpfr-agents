"""Release of an owner-approved store-level (③) request: recheck -> compute -> released -> audit."""

import json

import pandas as pd
import pytest

from cpfr.retailer import approvals, audit, store
from cpfr.retailer.tools import build_tools, release_approved, task_context

from conftest import RETAILER_WEEKS

WEEK = [d.strftime("%Y-%m-%d") for d in RETAILER_WEEKS]
RESULT_KEYS = {"request", "params", "decision", "reason", "rows", "suppressed_cells", "suppressed_weeks", "approval_id"}
ROW_KEYS = {"store_num", "upc", "week_end_date", "units", "spend", "avg_price", "avg_base_price",
            "feature_share", "display_share", "tpr_share"}


def _audit_lines(data_dir):
    path = audit.audit_path(data_dir)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _request(data_dir, upcs=(1001,), start=WEEK[1], end=WEEK[5], as_of=WEEK[3], task_id="task-1"):
    tools = {f.__name__: f for f in build_tools("KELLOGG", data_dir, as_of=as_of)}
    with task_context(task_id):
        out = tools["own_store_weekly"](upcs=list(upcs), start=start, end=end)
    assert out["decision"] == "needs_approval"
    return out["approval_id"]


@pytest.fixture
def approved(retailer_data_dir):
    approval_id = _request(retailer_data_dir)
    assert approvals.transition(retailer_data_dir, approval_id, "approved") == (True, "approved")
    return approval_id


def test_release_happy_path(retailer_data_dir, retailer_pos, approved):
    out = release_approved("KELLOGG", retailer_data_dir, approved)
    assert set(out) == RESULT_KEYS
    assert out["request"] == "own_store_weekly"
    assert out["params"] == {"upcs": [1001], "category": None, "start": WEEK[1], "end": WEEK[5]}
    assert (out["decision"], out["reason"], out["approval_id"]) == ("allow", "owner_approved", approved)
    assert out["suppressed_cells"] is None and out["suppressed_weeks"] is None
    json.dumps(out, allow_nan=False)

    # Hand check against the fixture: UPC 1001, weeks 1..3 (end clipped to the record's as-of).
    exp = retailer_pos[
        (retailer_pos.upc == 1001)
        & (retailer_pos.week_end_date >= RETAILER_WEEKS[1])
        & (retailer_pos.week_end_date <= RETAILER_WEEKS[3])
    ].sort_values(["store_num", "upc", "week_end_date"])
    rows = out["rows"]
    assert len(rows) == len(exp) == 17 + 15 + 17  # week 2 misses stores 101 and 102
    assert all(set(r) == ROW_KEYS for r in rows)
    assert [(r["store_num"], r["upc"], r["week_end_date"]) for r in rows] == [
        (s, u, w.strftime("%Y-%m-%d")) for s, u, w in zip(exp.store_num, exp.upc, exp.week_end_date)
    ]
    assert max(r["week_end_date"] for r in rows) == WEEK[3]
    for r, (_, e) in zip(rows, exp.iterrows()):
        assert r["units"] == e.units and r["spend"] == pytest.approx(e.spend)
        assert r["avg_price"] == pytest.approx(e.spend / e.units)
        assert r["avg_base_price"] == e.base_price
        assert r["feature_share"] == float(e.feature) and r["display_share"] == 0.0 and r["tpr_share"] == 0.0

    assert approvals.get(retailer_data_dir, approved)["state"] == "released"
    lines = _audit_lines(retailer_data_dir)
    assert [(l["decision"], l["reason"]) for l in lines] == [
        ("needs_approval", "store_level_requires_approval"),
        ("approved", "owner_approved"),
        ("allow", "owner_approved"),
    ]
    allow = lines[-1]
    assert allow["approval_id"] == approved and allow["rows"] == len(rows)
    assert allow["requester"] == "KELLOGG" and allow["request"] == "own_store_weekly"
    assert allow["as_of"] == WEEK[3]
    assert allow["params"] == {"upcs": [1001], "category": None, "start": WEEK[1], "end": WEEK[5]}
    assert allow["suppressed_cells"] is None and allow["suppressed_weeks"] is None


def test_missing_base_price_and_zero_units_become_none(retailer_data_dir):
    # UPC 1002, store 201, week 3 has NaN base_price in the fixture.
    approval_id = _request(retailer_data_dir, upcs=(1002,), start=WEEK[3], end=WEEK[3])
    approvals.transition(retailer_data_dir, approval_id, "approved")
    out = release_approved("KELLOGG", retailer_data_dir, approval_id)
    [nan_row] = [r for r in out["rows"] if r["store_num"] == 201]
    assert nan_row["avg_base_price"] is None and nan_row["avg_price"] == pytest.approx(3.5)
    json.dumps(out, allow_nan=False)


def test_zero_unit_row_has_null_avg_price(tmp_path, retailer_stores, retailer_products, retailer_pos):
    from cpfr.data import owners

    pos = retailer_pos.copy()
    zero = (pos.upc == 1001) & (pos.store_num == 101) & (pos.week_end_date == RETAILER_WEEKS[0])
    pos.loc[zero, ["units", "spend"]] = 0
    owners.build_retailer(retailer_stores, retailer_products, pos, tmp_path / "retailer" / "retailer.duckdb")
    approval_id = _request(tmp_path, start=WEEK[0], end=WEEK[0])
    approvals.transition(tmp_path, approval_id, "approved")
    out = release_approved("KELLOGG", tmp_path, approval_id)
    first = out["rows"][0]
    assert (first["store_num"], first["units"], first["avg_price"]) == (101, 0, None)


def test_as_of_bounds_approved_rows_even_if_later_sales_change(
    tmp_path, retailer_stores, retailer_products, retailer_pos
):
    from cpfr.data import owners

    boosted = retailer_pos.copy()
    boosted.loc[boosted.week_end_date > RETAILER_WEEKS[2], "units"] *= 1000
    owners.build_retailer(retailer_stores, retailer_products, boosted, tmp_path / "b" / "retailer" / "retailer.duckdb")
    owners.build_retailer(retailer_stores, retailer_products, retailer_pos, tmp_path / "a" / "retailer" / "retailer.duckdb")
    outs = []
    for d in (tmp_path / "a", tmp_path / "b"):
        approval_id = _request(d, start=None, end=None, as_of=WEEK[2])
        approvals.transition(d, approval_id, "approved")
        outs.append(release_approved("KELLOGG", d, approval_id)["rows"])
    assert outs[0] == outs[1]
    assert {r["week_end_date"] for r in outs[0]} == set(WEEK[:3])


def test_second_release_gives_nothing(retailer_data_dir, approved):
    assert release_approved("KELLOGG", retailer_data_dir, approved)["rows"]
    n = len(_audit_lines(retailer_data_dir))
    assert release_approved("KELLOGG", retailer_data_dir, approved) is None
    assert len(_audit_lines(retailer_data_dir)) == n


def test_lost_race_to_cancel_releases_nothing(retailer_data_dir, approved, monkeypatch):
    real = approvals.transition

    def cancel_first(data_dir, approval_id, to_state, **kwargs):
        if to_state == "released":
            real(data_dir, approval_id, "cancelled")
        return real(data_dir, approval_id, to_state, **kwargs)

    monkeypatch.setattr(approvals, "transition", cancel_first)
    assert release_approved("KELLOGG", retailer_data_dir, approved) is None
    assert approvals.get(retailer_data_dir, approved)["state"] == "cancelled"
    decisions = [l["decision"] for l in _audit_lines(retailer_data_dir)]
    assert "allow" not in decisions and decisions[-1] == "cancelled"


def test_recheck_failure_rejects_without_reading_pos(retailer_data_dir, retailer_products, approved, monkeypatch):
    changed = retailer_products.assign(
        manufacturer=retailer_products.manufacturer.where(retailer_products.upc != 1001, "GENERAL MI")
    )
    monkeypatch.setattr(store.RetailerStore, "products", lambda self: changed)

    def fail(*args, **kwargs):
        raise AssertionError("POS must not be queried")

    monkeypatch.setattr(store.RetailerStore, "pos", fail)
    out = release_approved("KELLOGG", retailer_data_dir, approved)
    assert (out["decision"], out["reason"], out["rows"], out["approval_id"]) == ("deny", "policy_recheck_failed", [], approved)
    assert out["suppressed_cells"] is None and out["suppressed_weeks"] is None
    assert approvals.get(retailer_data_dir, approved)["state"] == "rejected"
    last = _audit_lines(retailer_data_dir)[-1]
    assert (last["decision"], last["reason"], last["approval_id"], last["rows"]) == ("rejected", "policy_recheck_failed", approved, 0)


def test_compute_error_abandons_and_raises(retailer_data_dir, approved, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("db unreadable")

    monkeypatch.setattr(store.RetailerStore, "pos", broken)
    with pytest.raises(RuntimeError):
        release_approved("KELLOGG", retailer_data_dir, approved)
    assert approvals.get(retailer_data_dir, approved)["state"] == "abandoned"
    lines = _audit_lines(retailer_data_dir)
    assert (lines[-1]["decision"], lines[-1]["reason"], lines[-1]["approval_id"]) == ("abandoned", "release_failed", approved)
    assert "allow" not in [l["decision"] for l in lines]


def test_audit_failure_returns_no_rows_and_keeps_released(retailer_data_dir, approved, monkeypatch):
    real = audit.record

    def fail_allow(data_dir, **kwargs):
        if kwargs["decision"] == "allow":
            raise OSError("disk full")
        return real(data_dir, **kwargs)

    monkeypatch.setattr(audit, "record", fail_allow)
    with pytest.raises(OSError):
        release_approved("KELLOGG", retailer_data_dir, approved)
    assert approvals.get(retailer_data_dir, approved)["state"] == "released"


def test_other_requester_or_unknown_id_is_not_found(retailer_data_dir, approved):
    with pytest.raises(KeyError):
        release_approved("GENERAL MI", retailer_data_dir, approved)
    with pytest.raises(KeyError):
        release_approved("KELLOGG", retailer_data_dir, "nope")
    assert approvals.get(retailer_data_dir, approved)["state"] == "approved"


@pytest.mark.parametrize("state", ["pending", "rejected"])
def test_not_approved_record_releases_nothing(retailer_data_dir, state):
    approval_id = _request(retailer_data_dir)
    if state == "rejected":
        approvals.transition(retailer_data_dir, approval_id, "rejected")
    n = len(_audit_lines(retailer_data_dir))
    assert release_approved("KELLOGG", retailer_data_dir, approval_id) is None
    assert approvals.get(retailer_data_dir, approval_id)["state"] == state
    assert len(_audit_lines(retailer_data_dir)) == n


def test_released_rows_only_own_upcs_and_no_hidden_columns(retailer_data_dir):
    approval_id = _request(retailer_data_dir, upcs=(), start=WEEK[0], end=WEEK[0])
    approvals.transition(retailer_data_dir, approval_id, "approved")
    rows = release_approved("KELLOGG", retailer_data_dir, approval_id)["rows"]
    assert {r["upc"] for r in rows} == {1001, 1002}
    assert not {"visits", "hhs", "manufacturer", "segment"} & set(pd.DataFrame(rows).columns)
