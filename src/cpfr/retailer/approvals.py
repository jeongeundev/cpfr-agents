"""Approval records for store-level requests (own_store_weekly) and the owner's CLI.

Records live in <data_dir>/retailer/approvals.json. The A2A server and this module's CLI
are different processes, so every read-modify-write runs under an exclusive flock on the
retailer directory, and the file is replaced atomically (temp file + os.replace). The
retailer directory is never created here; a missing one raises FileNotFoundError.

Allowed transitions (anything else leaves the record unchanged, first recorded wins):
    pending -> approved -> released
    pending -> rejected (owner_rejected), approved -> rejected (policy_recheck_failed)
    pending|approved -> cancelled (requester_cancelled)
    pending -> abandoned (server_restart), approved -> abandoned (server_restart | release_failed)
Each actual transition except `released` appends one audit line. The `allow` line for a
release is written by the release code after it wins the `released` transition.

CLI: python -m cpfr.retailer.approvals list [--all] | approve <id> | reject <id> [--data-dir DIR]
"""

import argparse
import contextlib
import fcntl
import json
import os
import secrets
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from . import audit
from .policy import OWN_STORE

STATES = ("pending", "approved", "released", "rejected", "cancelled", "abandoned")
OPEN_STATES = frozenset({"pending", "approved"})
FINAL_STATES = frozenset(STATES) - OPEN_STATES
PARAM_KEYS = ("upcs", "start", "end")

# (from, to) -> reasons allowed for that transition; None means no audit line here.
_TRANSITIONS = {
    ("pending", "approved"): ("owner_approved",),
    ("approved", "released"): (None,),
    ("pending", "rejected"): ("owner_rejected",),
    ("approved", "rejected"): ("policy_recheck_failed",),
    ("pending", "cancelled"): ("requester_cancelled",),
    ("approved", "cancelled"): ("requester_cancelled",),
    ("pending", "abandoned"): ("server_restart",),
    ("approved", "abandoned"): ("server_restart", "release_failed"),
}
_DEFAULT_REASON = {
    "approved": "owner_approved",
    "released": None,
    "rejected": "owner_rejected",
    "cancelled": "requester_cancelled",
    "abandoned": "server_restart",
}
_TARGET_REASONS = {to: {r for (_, t), rs in _TRANSITIONS.items() if t == to for r in rs} for to in _DEFAULT_REASON}

APPROVE_WARNING = (
    "승인하면 이 요청자에게 해당 상품·기간의 매장별 판매가 실제 매장 번호와 함께 한 번 나갑니다. "
    "매장 1~4곳 단위 값이 포함되고, 등급별 결과와 맞춰 매장 등급을 추정할 수 있습니다."
)


def approvals_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "retailer" / "approvals.json"


def _now() -> str:
    return datetime.now(UTC).isoformat()


@contextlib.contextmanager
def _locked(data_dir: Path | str):
    """Exclusive cross-process lock on the retailer directory (no extra lock file)."""
    fd = os.open(approvals_path(data_dir).parent, os.O_RDONLY)  # missing dir -> FileNotFoundError
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def _load(data_dir: Path | str) -> list[dict]:
    path = approvals_path(data_dir)
    if not path.parent.is_dir():
        raise FileNotFoundError(f"retailer directory not found: {path.parent}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def _save(data_dir: Path | str, records: list[dict]) -> None:
    path = approvals_path(data_dir)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".approvals.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def _audit_event(data_dir: Path | str, record: dict, decision: str, reason: str) -> None:
    audit.record(
        data_dir,
        requester=record["requester"],
        as_of=record["as_of"],
        request=record["request"],
        params=record["params"],
        decision=decision,
        reason=reason,
        rows=0,
        suppressed_cells=None,
        suppressed_weeks=None,
        approval_id=record["approval_id"],
    )


def create(data_dir: Path | str, *, requester: str, params: dict, as_of: str | None, task_id: str) -> str:
    """Store a new pending record and return its approval id. Writes no audit line."""
    unknown = set(params) - set(PARAM_KEYS)
    if unknown:
        raise ValueError(f"unexpected approval params: {sorted(unknown)}")
    with _locked(data_dir):
        records = _load(data_dir)
        taken = {r["approval_id"] for r in records}
        approval_id = secrets.token_hex(6)
        while approval_id in taken:
            approval_id = secrets.token_hex(6)
        now = _now()
        records.append({
            "approval_id": approval_id,
            "requester": requester,
            "request": OWN_STORE,
            "params": {k: params.get(k) for k in PARAM_KEYS},
            "as_of": as_of,
            "task_id": task_id,
            "created": now,
            "updated": now,
            "state": "pending",
        })
        _save(data_dir, records)
    return approval_id


def transition(data_dir: Path | str, approval_id: str, to_state: str, *, reason: str | None = None) -> tuple[bool, str]:
    """Move a record to `to_state` if the transition table allows it.

    Returns (changed, state after the call). A disallowed transition (including any from a
    final state, or a reason that does not fit the current state) changes nothing and writes
    no audit line. The new state is saved before the audit line is written, both under the
    lock; an audit failure propagates with the new state kept. Unknown id -> KeyError.
    """
    if to_state not in _DEFAULT_REASON:
        raise ValueError(f"not a transition target: {to_state!r}")
    if reason is None:
        reason = _DEFAULT_REASON[to_state]
    if reason not in _TARGET_REASONS[to_state]:
        raise ValueError(f"reason {reason!r} does not fit target {to_state!r}")
    with _locked(data_dir):
        records = _load(data_dir)
        record = next((r for r in records if r["approval_id"] == approval_id), None)
        if record is None:
            raise KeyError(approval_id)
        if reason not in _TRANSITIONS.get((record["state"], to_state), ()):
            return False, record["state"]
        record["state"] = to_state
        record["updated"] = _now()
        _save(data_dir, records)
        if reason is not None:
            _audit_event(data_dir, record, to_state, reason)
    return True, to_state


def get(data_dir: Path | str, approval_id: str) -> dict | None:
    return next((r for r in _load(data_dir) if r["approval_id"] == approval_id), None)


def for_task(data_dir: Path | str, task_id: str) -> list[dict]:
    return [r for r in _load(data_dir) if r["task_id"] == task_id]


def all_records(data_dir: Path | str) -> list[dict]:
    return _load(data_dir)


def abandon_open(data_dir: Path | str) -> list[dict]:
    """Mark every pending/approved record abandoned (server restart); return those records."""
    with _locked(data_dir):
        records = _load(data_dir)
        changed = [r for r in records if r["state"] in OPEN_STATES]
        if not changed:
            return []
        now = _now()
        for r in changed:
            r["state"] = "abandoned"
            r["updated"] = now
        _save(data_dir, records)
        for r in changed:
            _audit_event(data_dir, r, "abandoned", "server_restart")
    return changed


# --- CLI ------------------------------------------------------------------------------------


def _format(r: dict) -> str:
    p = r["params"]
    upcs = ",".join(str(u) for u in p["upcs"] or [])
    return "\t".join(str(v) for v in (
        r["approval_id"], r["state"], r["requester"], r["request"], upcs, p["start"], p["end"], r["as_of"], r["created"],
    ))


def _decide(data_dir: str, approval_id: str, to_state: str) -> int:
    record = get(data_dir, approval_id)
    if record is None:
        print(f"approval not found: {approval_id}")
        return 1
    if record["state"] != "pending":
        print(f"not pending, unchanged: {approval_id} is {record['state']}")
        return 1
    if to_state == "approved":
        print(APPROVE_WARNING)
    changed, state = transition(data_dir, approval_id, to_state)
    if not changed:
        print(f"not pending, unchanged: {approval_id} is {state}")
        return 1
    print(f"{approval_id} {state}")
    return 0


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=argparse.SUPPRESS, help="data directory (default: $CPFR_DATA_DIR or data)")
    parser = argparse.ArgumentParser(prog="python -m cpfr.retailer.approvals", parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)
    lister = sub.add_parser("list", parents=[common], help="show pending and approved records")
    lister.add_argument("--all", action="store_true", help="include final states")
    for name in ("approve", "reject"):
        sub.add_parser(name, parents=[common], help=f"{name} a pending record").add_argument("approval_id")
    args = parser.parse_args(argv)
    data_dir = getattr(args, "data_dir", None) or os.environ.get("CPFR_DATA_DIR", "data")
    try:
        if args.command == "list":
            records = [r for r in all_records(data_dir) if args.all or r["state"] in OPEN_STATES]
            print("approval_id\tstate\trequester\trequest\tupcs\tstart\tend\tas_of\tcreated")
            for r in records:
                print(_format(r))
            return 0
        return _decide(data_dir, args.approval_id, "approved" if args.command == "approve" else "rejected")
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
