import json
import threading

import pytest

from cpfr.retailer import audit

FIELDS = {
    "ts", "requester", "as_of", "request", "params", "decision", "reason",
    "rows", "suppressed_cells", "suppressed_weeks", "approval_id",
}


def _entry(**overrides):
    base = dict(
        requester="ACME",
        as_of="2011-06-25",
        request="sales",
        params={"upcs": [1, 2], "start": "2011-01-01", "end": "2011-03-01"},
        decision="allow",
        reason="ok",
        rows=3,
        suppressed_cells=1,
        suppressed_weeks=None,
    )
    base.update(overrides)
    return base


@pytest.fixture
def data_dir(tmp_path):
    (tmp_path / "retailer").mkdir()
    return tmp_path


def _lines(data_dir):
    return audit.audit_path(data_dir).read_text().splitlines()


def test_field_set_is_exact(data_dir):
    audit.record(data_dir, **_entry())
    (line,) = _lines(data_dir)
    row = json.loads(line)
    assert set(row) == FIELDS
    assert row["params"] == {"upcs": [1, 2], "category": None, "start": "2011-01-01", "end": "2011-03-01"}
    assert row["suppressed_weeks"] is None
    assert row["approval_id"] is None
    assert row["ts"].endswith("+00:00")


def test_null_as_of_and_category_params(data_dir):
    audit.record(data_dir, **_entry(as_of=None, request="share", params={"category": "COLD CEREAL"},
                                    decision="deny", reason="bad_args", rows=0, suppressed_cells=None))
    row = json.loads(_lines(data_dir)[0])
    assert row["as_of"] is None
    assert row["params"] == {"upcs": None, "category": "COLD CEREAL", "start": None, "end": None}


def test_unknown_param_rejected(data_dir):
    with pytest.raises(ValueError):
        audit.record(data_dir, **_entry(params={"requester": "X"}))
    assert not audit.audit_path(data_dir).exists()


def test_calls_accumulate(data_dir):
    for i in range(3):
        audit.record(data_dir, **_entry(rows=i))
    lines = _lines(data_dir)
    assert [json.loads(line)["rows"] for line in lines] == [0, 1, 2]


def test_missing_retailer_dir_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        audit.record(tmp_path, **_entry())
    assert not (tmp_path / "retailer").exists()


def test_unwritable_path_raises(data_dir):
    audit.audit_path(data_dir).mkdir()  # a directory where the log file should be
    with pytest.raises(OSError):
        audit.record(data_dir, **_entry())


def test_concurrent_calls_keep_lines_intact(data_dir):
    n_threads, per_thread = 8, 50
    big = list(range(500))  # long lines make interleaving visible if it happened

    def worker(t):
        for i in range(per_thread):
            audit.record(data_dir, **_entry(requester=f"R{t}", rows=i, params={"upcs": big}))

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    rows = [json.loads(line) for line in _lines(data_dir)]
    assert len(rows) == n_threads * per_thread
    assert all(r["params"]["upcs"] == big for r in rows)


# --- extension: approval_id, value sets, auth-failure line ----------------------------


def test_value_sets_match_spec():
    assert audit.DECISIONS == {"allow", "deny", "needs_approval", "approved", "rejected", "cancelled", "abandoned"}
    assert audit.REASONS == {
        "ok", "unknown_requester", "invalid_request", "not_own_product", "not_own_category",
        "store_level_requires_approval", "owner_approved", "owner_rejected", "policy_recheck_failed",
        "requester_cancelled", "server_restart", "release_failed", "unauthenticated",
    }


def test_policy_values_are_accepted_audit_values():
    from cpfr.retailer import policy

    assert policy.DECISIONS <= audit.DECISIONS
    assert policy.REASONS <= audit.REASONS


def test_approval_id_is_recorded(data_dir):
    audit.record(data_dir, **_entry(request="own_store_weekly", decision="needs_approval",
                                    reason="store_level_requires_approval", rows=0,
                                    suppressed_cells=None, approval_id="abc123"))
    row = json.loads(_lines(data_dir)[0])
    assert row["approval_id"] == "abc123"


def test_auth_failure_line_allows_null_requester_and_request(data_dir):
    audit.record(data_dir, requester=None, as_of="2011-06-25", request=None, params={},
                 decision="deny", reason="unauthenticated", rows=0,
                 suppressed_cells=None, suppressed_weeks=None)
    row = json.loads(_lines(data_dir)[0])
    assert set(row) == FIELDS
    assert row["requester"] is None and row["request"] is None and row["approval_id"] is None
    assert row["params"] == {"upcs": None, "category": None, "start": None, "end": None}
    assert (row["decision"], row["reason"], row["rows"]) == ("deny", "unauthenticated", 0)


APPROVAL_EVENTS = [
    ("approved", "owner_approved", 0),
    ("rejected", "owner_rejected", 0),
    ("allow", "owner_approved", 7),
    ("cancelled", "requester_cancelled", 0),
    ("abandoned", "server_restart", 0),
    ("rejected", "policy_recheck_failed", 0),
    ("abandoned", "release_failed", 0),
]


def test_field_set_identical_across_all_event_kinds(data_dir):
    audit.record(data_dir, **_entry())  # existing tool decision
    audit.record(data_dir, **_entry(decision="needs_approval", reason="store_level_requires_approval",
                                    rows=0, suppressed_cells=None, approval_id="a1"))
    for decision, reason, rows in APPROVAL_EVENTS:
        audit.record(data_dir, **_entry(request="own_store_weekly", decision=decision, reason=reason,
                                        rows=rows, suppressed_cells=None, approval_id="a1"))
    audit.record(data_dir, requester=None, as_of=None, request=None, params={}, decision="deny",
                 reason="unauthenticated", rows=0, suppressed_cells=None, suppressed_weeks=None)
    rows = [json.loads(line) for line in _lines(data_dir)]
    assert len(rows) == 2 + len(APPROVAL_EVENTS) + 1
    assert all(set(r) == FIELDS for r in rows)
    assert all(set(r["params"]) == {"upcs", "category", "start", "end"} for r in rows)
