"""Manufacturer audit log: one JSON line per call, identical field set, no directory creation."""

import json

import pytest

from cpfr.manufacturer import audit

FIELDS = {"ts", "requester", "as_of", "request", "params", "decision", "reason", "rows"}


@pytest.fixture
def data_dir(tmp_path):
    (tmp_path / "manufacturer").mkdir()
    return tmp_path


def _lines(data_dir):
    return [json.loads(x) for x in (data_dir / "manufacturer" / "audit.jsonl").read_text().splitlines()]


def test_field_set_identical_across_lines(data_dir):
    audit.record(
        data_dir, requester="SHOPCO", as_of="2011-01-26", request="promo_plan_weekly",
        params={"upcs": [1001], "start": "2011-01-05", "end": None}, decision="allow", reason="ok", rows=3,
    )
    audit.record(
        data_dir, requester="SHOPCO", as_of=None, request="shipments_weekly",
        params={"upcs": None}, decision="deny", reason="not_own_product", rows=0,
    )
    audit.record(
        data_dir, requester=None, as_of=None, request=None,
        params={}, decision="deny", reason="unauthenticated", rows=0,
    )
    first, second, third = _lines(data_dir)
    for row in (first, second, third):
        assert set(row) == FIELDS
        assert set(row["params"]) == {"upcs", "start", "end"}
        assert row["ts"].endswith("+00:00")
    assert first["params"] == {"upcs": [1001], "start": "2011-01-05", "end": None}
    assert second["as_of"] is None and second["params"] == {"upcs": None, "start": None, "end": None}
    assert third["requester"] is None and third["request"] is None and third["reason"] == "unauthenticated"


def test_unserializable_param_stored_as_repr(data_dir):
    audit.record(
        data_dir, requester="SHOPCO", as_of=None, request="shipments_weekly",
        params={"upcs": {1001}, "start": object, "end": "2011-01-05"},
        decision="deny", reason="invalid_request", rows=0,
    )
    (row,) = _lines(data_dir)
    assert row["params"]["upcs"] == repr({1001})
    assert row["params"]["start"] == repr(object)
    assert row["params"]["end"] == "2011-01-05"


def test_unknown_param_rejected(data_dir):
    with pytest.raises(ValueError):
        audit.record(
            data_dir, requester="SHOPCO", as_of=None, request="shipments_weekly",
            params={"category": "X"}, decision="deny", reason="invalid_request", rows=0,
        )


def test_missing_manufacturer_dir_fails_without_creating_it(tmp_path):
    with pytest.raises(FileNotFoundError):
        audit.record(
            tmp_path, requester="SHOPCO", as_of=None, request="shipments_weekly",
            params={}, decision="allow", reason="ok", rows=0,
        )
    assert list(tmp_path.iterdir()) == []
