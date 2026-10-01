"""The retailer planner agent: an internal agent for the retailer's own staff.

It reads the retailer's own store (read-only, as-of bound in SQL) and asks one manufacturer
over A2A. It is never published on any server. Own sales need no export policy: they are the
retailer's own data shown to the retailer's own staff.

Questions to the manufacturer never carry model-written text. Arguments are checked by code
(request code, UPCs of that manufacturer's products only, dates on the 7-day week grid), and
only a fixed English template filled with the checked values goes out, as one text part of a
blocking (non-streaming) A2A message carrying the Bearer token. From the reply only the
single `policy_results` artifact is read, re-validated field by field, and rows past the own
horizon are dropped. The manufacturer's words (status message, error text) are never returned.

The data dir, as-of week, manufacturer URL, token and name are bound when the tools are built;
the LLM never sees them as tool arguments.

`run_consensus` runs the retailer-initiated consensus procedure of `cpfr.retailer.consensus`
through the same bound client: its questions go through `ask_manufacturer`, and the one
consensus message is the only exception to the template-only rule (one data part, no text).
`resend_consensus` sends a saved undelivered run again with the same settings, and
`list_undelivered_consensus` lists those runs.
"""

import datetime as dt
import math
import os
import re
import uuid
from collections.abc import Callable
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
from a2a.client import ClientCallContext, ClientConfig, ClientFactory
from a2a.helpers.proto_helpers import get_data_parts, new_data_part
from a2a.types import a2a_pb2 as pb
from a2a.utils.constants import PROTOCOL_VERSION_1_0, TransportProtocol
from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm

from cpfr.retailer import consensus
from cpfr.retailer.agent import DEFAULT_MODEL
from cpfr.retailer.store import RetailerStore, connect_readonly

# The only text ever sent to the manufacturer. Slots take checked values only.
REQUEST_TEMPLATE = (
    "Please answer this {request} request using your {request} tool with these arguments: "
    "upcs {upcs}; start {start}; end {end}. "
    "Here all means all of your own products and any means no date limit."
)

RESULTS_ARTIFACT = "policy_results"
HTTP_TIMEOUT = 120.0
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

# Expected row keys per request code; also the set of request codes.
ROW_KEYS = {
    "promo_plan_weekly": ("upc", "week_end_date", "feature_share", "display_share", "tpr_share", "avg_discount"),
    "shipments_weekly": ("upc", "week_end_date", "cases", "units"),
    "forecast_weekly": ("upc", "week_end_date", "forecast_units", "baseline_units", "lift", "promo_planned"),
}
REQUESTS = tuple(ROW_KEYS)
# Rows later than the effective as-of week plus this many days are dropped.
HORIZON_DAYS = {"shipments_weekly": 7, "promo_plan_weekly": 91, "forecast_weekly": 91}
# forecast_weekly values must be finite numbers (never null); promo_planned must be a bool.
FORECAST_NUMBERS = ("forecast_units", "baseline_units", "lift")
DECISIONS = ("allow", "deny")
REASONS = ("ok", "invalid_request", "not_own_product", "beyond_horizon")
PRODUCT_COLUMNS = ["upc", "description", "manufacturer", "category", "sub_category", "product_size"]

INSTRUCTION = """\
You are an internal assistant for the demand planners of a grocery retailer, in a CPFR
(collaborative forecasting) setting with one consumer goods manufacturer.

- Answer only with numbers returned by your tools. Never guess or invent values.
- list_products maps product names to UPCs, brands and categories for every product the
  retailer sells.
- chain_weekly_sales returns the retailer's own chain-wide weekly units and spend for the UPCs
  you give. It needs at least one UPC.
- ask_manufacturer sends one fixed-form question to the manufacturer: the request code
  promo_plan_weekly (the manufacturer's promotion plan), shipments_weekly (its shipments to
  the retailer) or forecast_weekly (its weekly demand forecast), optional UPCs of that manufacturer's own products, and optional start and end
  week-ending dates in YYYY-MM-DD form. Omitted UPCs mean all of its products. You cannot send
  any other words, and you cannot ask about other brands' products.
- Take manufacturer data only from results. For each result report its decision and reason;
  a deny result carries no rows.
- If status is invalid, fix the arguments using the reason. If it is failed, report the reason
  and do not retry blindly.
- If as_of_mismatch is true, warn that the manufacturer uses a different as-of week. If
  dropped_rows is above zero, say that rows beyond the planning horizon were removed.
- run_consensus runs the whole consensus forecast with the manufacturer at once: both
  forecasts, the promotion plan check for cells that differ a lot, the consensus numbers, the
  message to the manufacturer and the saved record. Say only the consensus numbers the tool
  computed; never compute or adjust them yourself. Explain each cell with its source: for a
  flagged cell where the manufacturer plans a promotion the manufacturer's number was chosen
  (manufacturer), for a flagged cell without one the retailer's number was chosen (retailer),
  and otherwise the two were averaged (average). If status is aborted, report the reason. If
  delivered is false, say the result was saved but the manufacturer did not confirm receipt,
  give its run_id and say that it can be sent again.
- Call resend_consensus only when the employee asks to send a run again. Never resend on your
  own and never repeat a resend automatically.
- When asked which runs were not delivered, answer with list_undelivered_consensus.
- After resend_consensus: if reason is already_received or ok, say the run was delivered; if it
  is already_delivered, say the run had already been delivered. If it is as_of_mismatch,
  forecast_mismatch, as_of_changed or forecast_changed, say that this run will not be accepted
  even if sent again and that a new run with run_consensus is needed. For any other reason,
  report the reason as it is.
"""


def _plain(value):
    """A JSON-safe Python value: dates as YYYY-MM-DD, NaN/NA as None, numpy scalars unboxed."""
    if isinstance(value, (pd.Timestamp, dt.date)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def _records(df: pd.DataFrame) -> list[dict]:
    return [{k: _plain(v) for k, v in rec.items()} for rec in df.to_dict("records")]


def _unproto(value):
    """Protobuf Struct numbers arrive as floats; integral ones (UPCs, counts) become ints."""
    if isinstance(value, dict):
        return {k: _unproto(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_unproto(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _date(value) -> dt.date | None:
    """A YYYY-MM-DD string as a date, else None."""
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _task_id(value) -> str | None:
    """A task id only if it is a canonical UUID string, so no server-written text travels in it."""
    try:
        return value if isinstance(value, str) and str(uuid.UUID(value)) == value.lower() else None
    except ValueError:
        return None


def _is_int(value) -> bool:
    return type(value) is int


def _is_number(value) -> bool:
    return value is None or (type(value) in (int, float) and not (type(value) is float and math.isnan(value)))


def _is_finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _reply(status: str, reason: str | None = None, **fields) -> dict:
    out = {
        "status": status,
        "request_id": None,
        "results": [],
        "manufacturer_as_of": None,
        "as_of_mismatch": False,
        "dropped_rows": 0,
        "reason": reason,
    }
    out.update(fields)
    return out


class _Malformed(ValueError):
    """The manufacturer's policy_results does not match the wire contract."""


def _clean_result(result) -> dict:
    """One result rebuilt from contract fields only; raises _Malformed on any deviation.

    Every string that survives is one of a fixed set or a YYYY-MM-DD date, so no free text
    written by the manufacturer can pass through.
    """
    if not isinstance(result, dict):
        raise _Malformed("result is not an object")
    request = result.get("request")
    if request not in ROW_KEYS:
        raise _Malformed("unknown request code")
    if result.get("decision") not in DECISIONS or result.get("reason") not in REASONS:
        raise _Malformed("unknown decision or reason")
    params = result.get("params")
    if not isinstance(params, dict):
        raise _Malformed("params is not an object")
    upcs = params.get("upcs")
    if not isinstance(upcs, list) or not all(_is_int(u) for u in upcs):
        raise _Malformed("params.upcs is not a list of integers")
    for key in ("start", "end"):
        if params.get(key) is not None and _date(params.get(key)) is None:
            raise _Malformed(f"params.{key} is not a date")
    rows = result.get("rows")
    if not isinstance(rows, list):
        raise _Malformed("rows is not a list")
    clean_rows = []
    for row in rows:
        if not isinstance(row, dict) or any(k not in row for k in ROW_KEYS[request]):
            raise _Malformed("row lacks contract keys")
        if not _is_int(row["upc"]) or _date(row["week_end_date"]) is None:
            raise _Malformed("row upc or week_end_date is malformed")
        if request == "forecast_weekly":
            if not all(_is_finite(row[k]) for k in FORECAST_NUMBERS) or type(row["promo_planned"]) is not bool:
                raise _Malformed("forecast row value is malformed")
        elif not all(_is_number(row[k]) for k in ROW_KEYS[request][2:]):
            raise _Malformed("row value is not a number")
        clean_rows.append({k: row[k] for k in ROW_KEYS[request]})
    return {
        "request": request,
        "params": {"upcs": upcs, "start": params.get("start"), "end": params.get("end")},
        "decision": result["decision"],
        "reason": result["reason"],
        "rows": clean_rows,
    }


def _read_policy_results(task: pb.Task) -> tuple[str | None, list[dict]]:
    """(manufacturer as_of, clean results) from the task's single policy_results artifact."""
    artifacts = [a for a in task.artifacts if a.name == RESULTS_ARTIFACT]
    if len(artifacts) != 1:
        raise _Malformed(f"expected one policy_results artifact, got {len(artifacts)}")
    data = get_data_parts(artifacts[0].parts)
    if len(data) != 1 or not isinstance(data[0], dict):
        raise _Malformed("policy_results must hold one data object")
    payload = _unproto(data[0])
    as_of = payload.get("as_of")
    if as_of is not None and _date(as_of) is None:
        raise _Malformed("as_of is not a date")
    if not isinstance(payload.get("results"), list):
        raise _Malformed("results is not a list")
    return as_of, [_clean_result(r) for r in payload["results"]]


def _error_reason(exc: Exception) -> str:
    """Exception type and HTTP status only: error messages may carry the manufacturer's text."""
    status = None
    seen = exc
    while seen is not None and status is None:
        if isinstance(seen, httpx.HTTPStatusError):
            status = seen.response.status_code
        seen = seen.__cause__ or seen.__context__
    suffix = f" (HTTP {status})" if status is not None else ""
    return f"manufacturer call failed: {type(exc).__name__}{suffix}"


def build_tools(
    data_dir: Path | str,
    manufacturer_url: str,
    token: str,
    manufacturer_name: str,
    as_of: dt.date | str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> list[Callable]:
    """The six planner tools. Raises ValueError if `manufacturer_name` has no products.

    `http_client` is injectable (tests); otherwise one client is opened per call.
    """
    configured = RetailerStore(data_dir, as_of).as_of
    configured_text = configured.isoformat() if configured else None
    with connect_readonly(data_dir) as con:
        last_week = con.execute("select max(week_end_date) from pos_weekly").fetchone()[0]
        products = con.execute("select upc, manufacturer from products").df()
    if isinstance(last_week, dt.datetime):
        last_week = last_week.date()
    effective = configured or last_week  # rule as_of: configured week, else the last POS week
    store = RetailerStore(data_dir, effective)
    own_upcs = {int(u) for u in products.loc[products.manufacturer == manufacturer_name, "upc"]}
    if not own_upcs:
        raise ValueError(f"manufacturer {manufacturer_name!r} has no products in the retailer's products table")

    card = pb.AgentCard(
        name="manufacturer",
        supported_interfaces=[
            pb.AgentInterface(
                protocol_binding=TransportProtocol.JSONRPC, url=manufacturer_url, protocol_version=PROTOCOL_VERSION_1_0
            )
        ],
        capabilities=pb.AgentCapabilities(streaming=False),
    )
    # The client factory adds the A2A-Version: 1.0 header to every request.
    auth = ClientCallContext(service_parameters={"Authorization": f"Bearer {token}"})

    def list_products() -> list[dict]:
        """List every product the retailer sells, all brands.

        Returns:
            One dict per product with upc, description, manufacturer, category, sub_category and
            product_size.
        """
        return _records(store.products()[PRODUCT_COLUMNS].sort_values("upc"))

    def chain_weekly_sales(upcs: list[int], start: str | None = None, end: str | None = None) -> dict:
        """The retailer's own chain-wide weekly sales per product (any brand).

        Args:
            upcs: One or more UPCs (see list_products). Required.
            start: First week-ending date, YYYY-MM-DD, inclusive.
            end: Last week-ending date, YYYY-MM-DD, inclusive.

        Returns:
            error (None on success) and rows: one dict per UPC and week with units and spend
            summed over all stores.
        """
        if not isinstance(upcs, list) or not upcs or not all(_is_int(u) for u in upcs):
            return {"error": "upcs must be a non-empty list of integer UPCs", "rows": []}
        for name, value in (("start", start), ("end", end)):
            if value is not None and _date(value) is None:
                return {"error": f"{name} must be a YYYY-MM-DD date", "rows": []}
        pos = store.pos(upcs=upcs, start=start, end=end)
        chain = pos.groupby(["upc", "week_end_date"], as_index=False)[["units", "spend"]].sum()
        return {"error": None, "rows": _records(chain.sort_values(["upc", "week_end_date"]))}

    def _check(request, upcs, start, end) -> tuple[str | None, str | None]:
        """(rendered text, None) when every argument passes, else (None, reason)."""
        if request not in REQUESTS:
            return None, f"request must be one of {', '.join(REQUESTS)}"
        upcs = [] if upcs is None else upcs
        if not isinstance(upcs, list) or not all(_is_int(u) for u in upcs):
            return None, "upcs must be a list of integer UPCs"
        if any(u not in own_upcs for u in upcs):
            return None, "upcs must all be products of the manufacturer being asked (see list_products)"
        days = {}
        for name, value in (("start", start), ("end", end)):
            if value is None:
                continue
            day = _date(value)
            if day is None:
                return None, f"{name} must be a YYYY-MM-DD date"
            if (day - last_week).days % 7:
                return None, f"{name} must be a week-ending date on the 7-day week grid"
            days[name] = day
        if "start" in days and "end" in days and days["start"] > days["end"]:
            return None, "start must not be after end"
        text = REQUEST_TEMPLATE.format(
            request=request,
            upcs=", ".join(str(u) for u in sorted(set(upcs))) or "all",
            start=days["start"].isoformat() if "start" in days else "any",
            end=days["end"].isoformat() if "end" in days else "any",
        )
        return text, None

    def _drop_beyond_horizon(results: list[dict]) -> tuple[list[dict], int]:
        dropped, kept = 0, []
        for result in results:
            limit = effective + dt.timedelta(days=HORIZON_DAYS[result["request"]])
            rows = [r for r in result["rows"] if _date(r["week_end_date"]) <= limit]
            dropped += len(result["rows"]) - len(rows)
            kept.append({**result, "rows": rows})
        return kept, dropped

    def _read_task(task: pb.Task) -> dict:
        request_id = _task_id(task.id)
        if task.status.state != pb.TaskState.TASK_STATE_COMPLETED:
            state = pb.TaskState.Name(task.status.state)
            return _reply("failed", f"manufacturer task ended in state {state}", request_id=request_id)
        try:
            manufacturer_as_of, results = _read_policy_results(task)
        except _Malformed as exc:
            return _reply("failed", f"manufacturer policy_results is malformed: {exc}", request_id=request_id)
        results, dropped = _drop_beyond_horizon(results)
        return _reply(
            "completed",
            request_id=request_id,
            results=results,
            manufacturer_as_of=manufacturer_as_of,
            as_of_mismatch=manufacturer_as_of != configured_text,
            dropped_rows=dropped,
        )

    async def _exchange(part: pb.Part):
        """Send one blocking message with the single `part`; the first response, else None.

        Transport errors, 401 and JSON-RPC errors propagate.
        """

        async def exchange(http: httpx.AsyncClient):
            client = ClientFactory(ClientConfig(streaming=False, httpx_client=http)).create(card)
            message = pb.Message(message_id=str(uuid.uuid4()), role=pb.Role.ROLE_USER, parts=[part])
            async for response in client.send_message(pb.SendMessageRequest(message=message), context=auth):
                return response
            return None

        if http_client is not None:
            return await exchange(http_client)
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as owned:
            return await exchange(owned)

    async def ask_manufacturer(
        request: str,
        upcs: list[int] | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict:
        """Ask the manufacturer a fixed-form question; waits until it answers.

        Args:
            request: promo_plan_weekly (its weekly promotion plan), shipments_weekly (its weekly
                shipments to the retailer) or forecast_weekly (its weekly demand forecast for the
                13 weeks after its as-of week).
            upcs: UPCs of the manufacturer's own products; omitted or empty means all of them.
            start: First week-ending date, YYYY-MM-DD, inclusive. Future weeks are allowed.
            end: Last week-ending date, YYYY-MM-DD, inclusive. Future weeks are allowed.

        Returns:
            status (completed, failed or invalid), request_id, results (the only data to use),
            manufacturer_as_of, as_of_mismatch, dropped_rows and reason.
        """
        text, reason = _check(request, upcs, start, end)
        if text is None:
            return _reply("invalid", reason)
        try:
            response = await _exchange(pb.Part(text=text))
            if response is None:
                return _reply("failed", "manufacturer sent no reply")
            if not response.HasField("task"):
                return _reply("failed", "manufacturer replied without a task")
            return _read_task(response.task)
        except Exception as exc:  # transport errors, 401, JSON-RPC errors
            return _reply("failed", _error_reason(exc))

    async def _push(payload: dict) -> pb.Task | None:
        """Send the consensus message as one data part with no text."""
        response = await _exchange(new_data_part(payload))
        return response.task if response is not None and response.HasField("task") else None

    async def run_consensus() -> dict:
        """Run the consensus forecast with the manufacturer now: compute, ask, combine, send, save.

        Returns:
            status (completed or aborted), reason, run_id, as_of, delivered, flagged_cells and
            cells: one dict per UPC and week with upc, week_end_date, retailer_forecast,
            manufacturer_forecast, rel_diff, flagged, consensus and source.
        """
        return await consensus.run(
            data_dir=data_dir,
            manufacturer_name=manufacturer_name,
            own_upcs=own_upcs,
            configured=configured,
            effective=effective,
            ask=ask_manufacturer,
            push=_push,
        )

    def list_undelivered_consensus() -> dict:
        """List saved consensus runs with the manufacturer that it has not confirmed receiving.

        Returns:
            runs: one dict per run, oldest first, with run_id, as_of and created_at (no numbers).
        """
        return consensus.list_undelivered(data_dir, manufacturer_name)

    async def resend_consensus(run_id: str) -> dict:
        """Send one saved, undelivered consensus run to the manufacturer again. Use only when asked.

        The same run is sent (same run_id and numbers, after checking that the retailer forecast
        is unchanged); it is not a new run.

        Args:
            run_id: The run_id of a saved run (from run_consensus or list_undelivered_consensus).

        Returns:
            run_id, status (sent, or refused when nothing was sent), reason and delivered (true
            when the manufacturer has the run; null when the run_id is unknown).
        """
        return await consensus.resend(
            data_dir=data_dir,
            manufacturer_name=manufacturer_name,
            own_upcs=own_upcs,
            configured=configured,
            effective=effective,
            run_id=run_id,
            ask=ask_manufacturer,
            push=_push,
        )

    return [
        list_products,
        chain_weekly_sales,
        ask_manufacturer,
        run_consensus,
        list_undelivered_consensus,
        resend_consensus,
    ]


def build_planner_agent(
    data_dir: Path | str,
    manufacturer_url: str,
    token: str,
    manufacturer_name: str,
    as_of: dt.date | str | None = None,
    model: str | BaseLlm = DEFAULT_MODEL,
    http_client: httpx.AsyncClient | None = None,
) -> LlmAgent:
    """A planner agent reading `data_dir`/retailer up to `as_of`, asking `manufacturer_name`.

    Does not call the model. Raises ValueError if `manufacturer_name` has no products.
    """
    return LlmAgent(
        name="retailer_planner",
        model=model,
        description="Retailer planner assistant that asks the manufacturer only through fixed-form requests.",
        instruction=INSTRUCTION,
        tools=build_tools(data_dir, manufacturer_url, token, manufacturer_name, as_of=as_of, http_client=http_client),
    )


def planner_from_env() -> LlmAgent:
    """Build from CPFR_MANUFACTURER_URL, _TOKEN and _NAME (required), CPFR_AS_OF, CPFR_DATA_DIR, CPFR_MODEL."""
    values = {}
    for name in ("CPFR_MANUFACTURER_URL", "CPFR_MANUFACTURER_TOKEN", "CPFR_MANUFACTURER_NAME"):
        values[name] = os.environ.get(name)
        if not values[name]:
            raise RuntimeError(f"{name} must be set (see docs/operations.md)")
    return build_planner_agent(
        data_dir=os.environ.get("CPFR_DATA_DIR", "data"),
        manufacturer_url=values["CPFR_MANUFACTURER_URL"],
        token=values["CPFR_MANUFACTURER_TOKEN"],
        manufacturer_name=values["CPFR_MANUFACTURER_NAME"],
        as_of=os.environ.get("CPFR_AS_OF") or None,
        model=os.environ.get("CPFR_MODEL", DEFAULT_MODEL),
    )
