"""One backtest origin: a full consensus run between the two organizations, in a throwaway data dir.

The real stores are symlinked into a fresh temp dir, so audit lines and both consensus records
land there and the temp dir is removed afterwards. The manufacturer A2A app runs in-process with
the stand-in model and is reached through httpx.ASGITransport (no port). Scored numbers are read
from the retailer's saved record, not from the run's return value.
"""

import asyncio
import datetime as dt
import json
import secrets
import sys
import tempfile
from pathlib import Path

import httpx

from cpfr.evaluation.standin import StandInLlm
from cpfr.manufacturer import server
from cpfr.retailer import planner

MANUFACTURER = "KELLOGG"
MANUFACTURER_FILES = ("products.parquet", "shipments.parquet", "promo_plan.parquet")
URL = "http://manufacturer.invalid"


def _link(data_dir: Path, tmp: Path) -> None:
    (tmp / "retailer").mkdir()
    (tmp / "retailer" / "retailer.duckdb").symlink_to((data_dir / "retailer" / "retailer.duckdb").resolve())
    (tmp / "manufacturer").mkdir()
    for name in MANUFACTURER_FILES:
        (tmp / "manufacturer" / name).symlink_to((data_dir / "manufacturer" / name).resolve())


async def _consensus(tmp: Path, as_of: str) -> dict:
    token = secrets.token_urlsafe(32)
    app = server.create_app(tmp, as_of=as_of, model=StandInLlm(), tokens={token: "RETAILER"})
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), timeout=planner.HTTP_TIMEOUT)
    try:
        tools = planner.build_tools(tmp, URL, token, MANUFACTURER, as_of=as_of, http_client=http)
        return await {t.__name__: t for t in tools}["run_consensus"]()
    finally:
        await http.aclose()
        await app.state.request_handler.aclose()


def run_origin(data_dir: Path | str, as_of: dt.date | str) -> dict:
    """{"as_of", "status", "reason", "delivered", "cells"} for one consensus run at `as_of`.

    Aborted runs (or any exception, reason "error") give delivered None and no cells.
    """
    as_of = dt.date.fromisoformat(str(as_of)).isoformat()
    aborted = {"as_of": as_of, "status": "aborted", "delivered": None, "cells": []}
    try:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            _link(Path(data_dir), tmp)
            out = asyncio.run(_consensus(tmp, as_of))
            if out["status"] != "completed":
                return {**aborted, "reason": out["reason"]}
            path = tmp / "retailer" / "consensus" / f"{out['run_id']}.json"
            record = json.loads(path.read_text(encoding="utf-8"))
            return {"as_of": as_of, "status": "completed", "reason": out["reason"],
                    "delivered": record["delivered"], "cells": record["cells"]}
    except Exception as exc:  # the message may carry data; only the type name leaves
        print(type(exc).__name__, file=sys.stderr)
        return {**aborted, "reason": "error"}
