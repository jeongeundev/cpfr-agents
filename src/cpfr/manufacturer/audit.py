"""Append-only audit log of manufacturer export policy decisions.

One JSON line per tool call or authentication failure is appended to
<data_dir>/manufacturer/audit.jsonl. Every line has the same field set.
Only request metadata and row counts are recorded, never data values or tokens.
Write failures propagate so the caller can refuse to return rows.
"""

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

PARAM_KEYS = ("upcs", "start", "end")

_lock = threading.Lock()


def audit_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "manufacturer" / "audit.jsonl"


def _jsonable(value):
    """The value as passed, or its repr when JSON cannot encode it."""
    try:
        json.dumps(value, allow_nan=False)
        return value
    except (TypeError, ValueError):
        return repr(value)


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
) -> dict:
    """Append one decision line and return the written entry.

    `params` holds the tool arguments as passed; only PARAM_KEYS are allowed, absent keys are
    stored as null. `requester` and `request` are None only for an authentication-failure line.
    The manufacturer directory must already exist; it is never created here.
    """
    unknown = set(params) - set(PARAM_KEYS)
    if unknown:
        raise ValueError(f"unexpected audit params: {sorted(unknown)}")
    entry = {
        "ts": datetime.now(UTC).isoformat(),
        "requester": requester,
        "as_of": as_of,
        "request": request,
        "params": {k: _jsonable(params.get(k)) for k in PARAM_KEYS},
        "decision": decision,
        "reason": reason,
        "rows": rows,
    }
    line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
    path = audit_path(data_dir)
    with _lock:
        # O_CREAT creates only the file; a missing manufacturer dir raises FileNotFoundError.
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            written = os.write(fd, line)
        finally:
            os.close(fd)
    if written != len(line):
        raise OSError(f"short audit write: {written} of {len(line)} bytes")
    return entry
