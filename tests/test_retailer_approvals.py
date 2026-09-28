import json
import multiprocessing as mp
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cpfr.retailer import approvals, audit

ROOT = Path(__file__).resolve().parents[1]
STATES = ["pending", "approved", "released", "rejected", "cancelled", "abandoned"]
FINAL = {"released", "rejected", "cancelled", "abandoned"}
PARAMS = {"upcs": [1001, 1002], "start": "2011-01-05", "end": "2011-02-09"}
AUDIT_FIELDS = {
    "ts", "requester", "as_of", "request", "params", "decision", "reason",
    "rows", "suppressed_cells", "suppressed_weeks", "approval_id",
}
WARNING = (
    "승인하면 이 요청자에게 해당 상품·기간의 매장별 판매가 실제 매장 번호와 함께 한 번 나갑니다. "
    "매장 1~4곳 단위 값이 포함되고, 등급별 결과와 맞춰 매장 등급을 추정할 수 있습니다."
)

# (from, to, reason) -> audit line expected; None reason means the default for the target.
ALLOWED = {
    ("pending", "approved"): [("owner_approved", True)],
    ("approved", "released"): [(None, False)],
    ("pending", "rejected"): [("owner_rejected", True)],
    ("approved", "rejected"): [("policy_recheck_failed", True)],
    ("pending", "cancelled"): [("requester_cancelled", True)],
    ("approved", "cancelled"): [("requester_cancelled", True)],
    ("pending", "abandoned"): [("server_restart", True)],
    ("approved", "abandoned"): [("server_restart", True), ("release_failed", True)],
}


@pytest.fixture
def data_dir(tmp_path):
    (tmp_path / "retailer").mkdir()
    return tmp_path


def _create(data_dir, task_id="task-1", requester="KELLOGG", params=PARAMS):
    return approvals.create(data_dir, requester=requester, params=params, as_of="2011-02-09", task_id=task_id)


def _audit(data_dir):
    path = audit.audit_path(data_dir)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _to_state(data_dir, approval_id, state):
    """Drive a fresh record to `state` along allowed transitions."""
    path = {"pending": [], "approved": ["approved"], "released": ["approved", "released"],
            "rejected": ["rejected"], "cancelled": ["cancelled"], "abandoned": ["abandoned"]}[state]
    for step in path:
        changed, _ = approvals.transition(data_dir, approval_id, step)
        assert changed


# --- create / read ---------------------------------------------------------------------


def test_create_records_pending(data_dir):
    aid = _create(data_dir)
    rec = approvals.get(data_dir, aid)
    assert rec["approval_id"] == aid
    assert rec["state"] == "pending"
    assert rec["requester"] == "KELLOGG"
    assert rec["request"] == "own_store_weekly"
    assert rec["params"] == PARAMS
    assert rec["as_of"] == "2011-02-09"
    assert rec["task_id"] == "task-1"
    assert rec["created"].endswith("+00:00")
    assert approvals.approvals_path(data_dir) == data_dir / "retailer" / "approvals.json"
    assert _audit(data_dir) == []  # the tool, not the store, writes the needs_approval line


def test_create_rejects_unexpected_params(data_dir):
    with pytest.raises(ValueError):
        _create(data_dir, params={**PARAMS, "category": "COLD CEREAL"})
    assert approvals.all_records(data_dir) == []


def test_ids_unique_and_for_task_filters(data_dir):
    a = _create(data_dir, task_id="t1")
    b = _create(data_dir, task_id="t2")
    c = _create(data_dir, task_id="t1")
    assert len({a, b, c}) == 3
    assert [r["approval_id"] for r in approvals.for_task(data_dir, "t1")] == [a, c]
    assert approvals.for_task(data_dir, "nope") == []


def test_get_unknown_is_none_and_transition_unknown_raises(data_dir):
    assert approvals.get(data_dir, "missing") is None
    with pytest.raises(KeyError):
        approvals.transition(data_dir, "missing", "approved")


def test_missing_retailer_dir_fails_and_is_not_created(tmp_path):
    with pytest.raises(FileNotFoundError):
        _create(tmp_path)
    with pytest.raises(FileNotFoundError):
        approvals.get(tmp_path, "x")
    with pytest.raises(FileNotFoundError):
        approvals.abandon_open(tmp_path)
    assert not (tmp_path / "retailer").exists()


def test_only_approvals_file_left_behind(data_dir):
    aid = _create(data_dir)
    approvals.transition(data_dir, aid, "approved")
    assert {p.name for p in (data_dir / "retailer").iterdir()} == {"approvals.json", "audit.jsonl"}


# --- transition table --------------------------------------------------------------------


@pytest.mark.parametrize("src,dst", [(s, d) for s in STATES for d in STATES])
def test_transition_table(data_dir, src, dst):
    aid = _create(data_dir)
    _to_state(data_dir, aid, src)
    before = len(_audit(data_dir))
    if dst == "pending":  # never a transition target
        with pytest.raises(ValueError):
            approvals.transition(data_dir, aid, dst)
        assert approvals.get(data_dir, aid)["state"] == src
        return
    cases = ALLOWED.get((src, dst))
    if cases is None:
        changed, state = approvals.transition(data_dir, aid, dst)
        assert (changed, state) == (False, src)
        assert approvals.get(data_dir, aid)["state"] == src
        assert len(_audit(data_dir)) == before
        return
    reason, audited = cases[0]
    changed, state = approvals.transition(data_dir, aid, dst, reason=reason)
    assert (changed, state) == (True, dst)
    assert approvals.get(data_dir, aid)["state"] == dst
    lines = _audit(data_dir)[before:]
    if not audited:
        assert lines == []
        return
    [line] = lines
    assert set(line) == AUDIT_FIELDS
    assert (line["decision"], line["reason"]) == (dst, reason)
    assert line["approval_id"] == aid
    assert line["requester"] == "KELLOGG"
    assert line["request"] == "own_store_weekly"
    assert line["as_of"] == "2011-02-09"
    assert line["params"] == {**PARAMS, "category": None}
    assert (line["rows"], line["suppressed_cells"], line["suppressed_weeks"]) == (0, None, None)


def test_default_reasons(data_dir):
    expected = {"approved": "owner_approved", "rejected": "owner_rejected",
                "cancelled": "requester_cancelled", "abandoned": "server_restart"}
    for dst, reason in expected.items():
        aid = _create(data_dir)
        assert approvals.transition(data_dir, aid, dst) == (True, dst)
        assert _audit(data_dir)[-1]["reason"] == reason


def test_approved_to_abandoned_on_release_failure(data_dir):
    aid = _create(data_dir)
    _to_state(data_dir, aid, "approved")
    assert approvals.transition(data_dir, aid, "abandoned", reason="release_failed") == (True, "abandoned")
    assert _audit(data_dir)[-1]["reason"] == "release_failed"


@pytest.mark.parametrize("src,dst,reason", [
    ("approved", "rejected", "owner_rejected"),       # owner reject is only from pending
    ("pending", "rejected", "policy_recheck_failed"),  # recheck happens only at resume of approved
    ("pending", "abandoned", "release_failed"),        # release happens only from approved
])
def test_reason_must_fit_source_state(data_dir, src, dst, reason):
    aid = _create(data_dir)
    _to_state(data_dir, aid, src)
    before = len(_audit(data_dir))
    assert approvals.transition(data_dir, aid, dst, reason=reason) == (False, src)
    assert len(_audit(data_dir)) == before


@pytest.mark.parametrize("dst,reason", [
    ("approved", "server_restart"), ("rejected", "requester_cancelled"), ("released", "owner_approved"),
    ("cancelled", "ok"), ("bogus", None),
])
def test_bad_target_or_reason_raises(data_dir, dst, reason):
    aid = _create(data_dir)
    with pytest.raises(ValueError):
        approvals.transition(data_dir, aid, dst, reason=reason)
    assert approvals.get(data_dir, aid)["state"] == "pending"


@pytest.mark.parametrize("final", sorted(FINAL))
def test_final_states_are_immutable(data_dir, final):
    aid = _create(data_dir)
    _to_state(data_dir, aid, final)
    record = approvals.get(data_dir, aid)
    for dst in STATES:
        for reason, _ in ALLOWED.get(("pending", dst), []) + ALLOWED.get(("approved", dst), []):
            assert approvals.transition(data_dir, aid, dst, reason=reason) == (False, final)
    assert approvals.get(data_dir, aid) == record


def test_abandon_open(data_dir):
    p = _create(data_dir, task_id="a")
    a = _create(data_dir, task_id="b")
    _to_state(data_dir, a, "approved")
    done = {s: _create(data_dir) for s in FINAL}
    for s, aid in done.items():
        _to_state(data_dir, aid, s)
    before = len(_audit(data_dir))
    out = approvals.abandon_open(data_dir)
    assert sorted(r["approval_id"] for r in out) == sorted([p, a])
    assert all(r["state"] == "abandoned" for r in out)
    assert approvals.get(data_dir, p)["state"] == approvals.get(data_dir, a)["state"] == "abandoned"
    assert {s: approvals.get(data_dir, aid)["state"] for s, aid in done.items()} == {s: s for s in FINAL}
    lines = _audit(data_dir)[before:]
    assert sorted(line["approval_id"] for line in lines) == sorted([p, a])
    assert all((line["decision"], line["reason"]) == ("abandoned", "server_restart") for line in lines)
    assert approvals.abandon_open(data_dir) == []


def test_abandon_open_without_file(data_dir):
    assert approvals.abandon_open(data_dir) == []


# --- cross-process atomicity -------------------------------------------------------------


def _race_worker(data_dir, ids, dst, barrier, out):
    results = {}
    for aid in ids:
        barrier.wait()
        results[aid] = approvals.transition(data_dir, aid, dst)[0]
    out.put((dst, results))


def _race(data_dir, ids, targets):
    ctx = mp.get_context("spawn")
    barrier, out = ctx.Barrier(2), ctx.Queue()
    procs = [ctx.Process(target=_race_worker, args=(str(data_dir), ids, dst, barrier, out)) for dst in targets]
    for p in procs:
        p.start()
    got = dict(out.get(timeout=60) for _ in procs)
    for p in procs:
        p.join(timeout=60)
        assert p.exitcode == 0
    return got


@pytest.mark.parametrize("start,targets", [
    ("approved", ("released", "cancelled")),  # a release racing a requester cancel
    ("pending", ("approved", "rejected")),    # two owner decisions
])
def test_concurrent_exclusive_transitions_one_wins(data_dir, start, targets):
    ids = [_create(data_dir, task_id=f"t{i}") for i in range(15)]
    for aid in ids:
        _to_state(data_dir, aid, start)
    before = len(_audit(data_dir))
    got = _race(data_dir, ids, targets)
    lines = _audit(data_dir)[before:]
    for aid in ids:
        won = [dst for dst in targets if got[dst][aid]]
        assert len(won) == 1
        assert approvals.get(data_dir, aid)["state"] == won[0]
        audited = [line["decision"] for line in lines if line["approval_id"] == aid]
        assert audited == ([] if won[0] == "released" else won)


def test_concurrent_approve_vs_cancel_never_approves_after_cancel(data_dir):
    ids = [_create(data_dir, task_id=f"t{i}") for i in range(15)]
    got = _race(data_dir, ids, ("approved", "cancelled"))
    lines = _audit(data_dir)
    for aid in ids:
        assert got["cancelled"][aid]  # cancel is allowed from both pending and approved
        assert approvals.get(data_dir, aid)["state"] == "cancelled"
        audited = [line["decision"] for line in lines if line["approval_id"] == aid]
        # Serial order only: either the approval came first, or it lost and left no trace.
        assert audited == (["approved", "cancelled"] if got["approved"][aid] else ["cancelled"])


def _create_worker(data_dir, n):
    for i in range(n):
        approvals.create(data_dir, requester=f"R{os.getpid()}", params=PARAMS, as_of=None, task_id=str(i))


def test_concurrent_creates_lose_nothing(data_dir):
    ctx = mp.get_context("spawn")
    procs = [ctx.Process(target=_create_worker, args=(str(data_dir), 10)) for _ in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=60)
        assert p.exitcode == 0
    records = approvals.all_records(data_dir)
    assert len(records) == 40
    assert len({r["approval_id"] for r in records}) == 40


def _locked_transition(data_dir, aid, out):
    out.put(approvals.transition(data_dir, aid, "approved"))


def test_lock_is_held_across_processes(data_dir):
    aid = _create(data_dir)
    ctx = mp.get_context("spawn")
    out = ctx.Queue()
    with approvals._locked(data_dir):
        p = ctx.Process(target=_locked_transition, args=(str(data_dir), aid, out))
        p.start()
        time.sleep(1.0)
        assert out.empty()  # the other process waits on the lock
        assert approvals.get(data_dir, aid)["state"] == "pending"
    assert out.get(timeout=30) == (True, "approved")
    p.join(timeout=30)


# --- CLI ------------------------------------------------------------------------------------


def test_cli_list_shows_open_only(data_dir, capsys):
    p = _create(data_dir)
    a = _create(data_dir, requester="POST")
    _to_state(data_dir, a, "approved")
    r = _create(data_dir)
    _to_state(data_dir, r, "rejected")
    assert approvals.main(["list", "--data-dir", str(data_dir)]) == 0
    out = capsys.readouterr().out
    assert p in out and a in out and r not in out
    for text in ("KELLOGG", "POST", "own_store_weekly", "1001", "1002", "2011-01-05", "2011-02-09", "pending", "approved"):
        assert text in out
    assert approvals.get(data_dir, p)["created"] in out
    assert approvals.main(["list", "--all", "--data-dir", str(data_dir)]) == 0
    assert r in capsys.readouterr().out


def test_cli_data_dir_from_env(data_dir, capsys, monkeypatch):
    aid = _create(data_dir)
    monkeypatch.setenv("CPFR_DATA_DIR", str(data_dir))
    assert approvals.main(["list"]) == 0
    assert aid in capsys.readouterr().out


def test_cli_approve_prints_warning_and_audits(data_dir, capsys):
    aid = _create(data_dir)
    assert approvals.main(["approve", aid, "--data-dir", str(data_dir)]) == 0
    assert WARNING in capsys.readouterr().out
    assert approvals.get(data_dir, aid)["state"] == "approved"
    [line] = _audit(data_dir)
    assert (line["decision"], line["reason"], line["approval_id"]) == ("approved", "owner_approved", aid)


def test_cli_reject_audits(data_dir):
    aid = _create(data_dir)
    assert approvals.main(["reject", aid, "--data-dir", str(data_dir)]) == 0
    assert approvals.get(data_dir, aid)["state"] == "rejected"
    [line] = _audit(data_dir)
    assert (line["decision"], line["reason"], line["approval_id"]) == ("rejected", "owner_rejected", aid)


@pytest.mark.parametrize("state", ["approved", *sorted(FINAL)])
@pytest.mark.parametrize("command", ["approve", "reject"])
def test_cli_non_pending_unchanged_nonzero(data_dir, capsys, state, command):
    aid = _create(data_dir)
    _to_state(data_dir, aid, state)
    before = len(_audit(data_dir))
    assert approvals.main([command, aid, "--data-dir", str(data_dir)]) != 0
    assert state in capsys.readouterr().out
    assert approvals.get(data_dir, aid)["state"] == state
    assert len(_audit(data_dir)) == before


def test_cli_cancelled_then_approve_changes_nothing(data_dir, capsys):
    aid = _create(data_dir)
    approvals.transition(data_dir, aid, "cancelled")
    assert approvals.main(["approve", aid, "--data-dir", str(data_dir)]) != 0
    assert "cancelled" in capsys.readouterr().out
    assert [line["decision"] for line in _audit(data_dir)] == ["cancelled"]


def test_cli_unknown_id_nonzero(data_dir):
    assert approvals.main(["approve", "missing", "--data-dir", str(data_dir)]) != 0


def test_cli_missing_retailer_dir_nonzero(tmp_path):
    assert approvals.main(["list", "--data-dir", str(tmp_path)]) != 0
    assert not (tmp_path / "retailer").exists()


def test_cli_module_entrypoint(data_dir):
    aid = _create(data_dir)
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    run = lambda *args: subprocess.run(  # noqa: E731
        [sys.executable, "-m", "cpfr.retailer.approvals", *args, "--data-dir", str(data_dir)],
        capture_output=True, text=True, env=env, cwd=ROOT,
    )
    ok = run("approve", aid)
    assert ok.returncode == 0 and WARNING in ok.stdout
    again = run("approve", aid)
    assert again.returncode != 0 and "approved" in again.stdout
