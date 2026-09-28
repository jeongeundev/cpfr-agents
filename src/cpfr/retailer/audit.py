"""Append-only audit log of export policy decisions and approval events.

One JSON line per event (tool call, approval transition, authentication failure) is
appended to <data_dir>/retailer/audit.jsonl. Every line has the same field set.
Only request metadata and counts are recorded, never data values.
Write failures propagate so the caller can refuse to return rows.
"""

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

PARAM_KEYS = ("upcs", "category", "start", "end")
DECISIONS = frozenset({"allow", "deny", "needs_approval", "approved", "rejected", "cancelled", "abandoned"})
REASONS = frozenset({
    # policy decisions
    "ok",
    "unknown_requester",
    "invalid_request",
    "not_own_product",
    "not_own_category",
    "store_level_requires_approval",
    # approval events and authentication
    "owner_approved",
    "owner_rejected",
    "policy_recheck_failed",
    "requester_cancelled",
    "server_restart",
    "release_failed",
    "unauthenticated",
})

_lock = threading.Lock()


def audit_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "retailer" / "audit.jsonl"


def record(
    data_dir: Path | str,
    *,
    requester: str | None,
    as_of: str | None,
    request: str | None,
    params: dict,
    decision: str,
    reason: str,
    rows: int,
    suppressed_cells: int | None,
    suppressed_weeks: int | None,
    approval_id: str | None = None,
) -> dict:
    """Append one decision line and return the written entry.

    `params` holds the tool arguments as passed; only PARAM_KEYS are allowed,
    absent keys are stored as null. `requester` and `request` are None only for an
    authentication-failure line. The retailer directory must already exist.
    """
    unknown = set(params) - set(PARAM_KEYS)
    if unknown:
        raise ValueError(f"unexpected audit params: {sorted(unknown)}")
    entry = {
        "ts": datetime.now(UTC).isoformat(),
        "requester": requester,
        "as_of": as_of,
        "request": request,
        "params": {k: params.get(k) for k in PARAM_KEYS},
        "decision": decision,
        "reason": reason,
        "rows": rows,
        "suppressed_cells": suppressed_cells,
        "suppressed_weeks": suppressed_weeks,
        "approval_id": approval_id,
    }
    line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
    path = audit_path(data_dir)
    with _lock:
        # O_CREAT creates only the file; a missing retailer dir raises FileNotFoundError.
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            written = os.write(fd, line)
        finally:
            os.close(fd)
    if written != len(line):
        raise OSError(f"short audit write: {written} of {len(line)} bytes")
    return entry
