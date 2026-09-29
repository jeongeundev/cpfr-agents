"""LLM-facing tools of the manufacturer agent, bound to one data dir, as-of week and retailer.

Own-data tools read the manufacturer store only (as_of applied there) and need no export
policy or audit: they serve the manufacturer's own staff.

Retailer tools never send model-written text. Arguments are checked by code, and only a
fixed English template filled with the checked request code, integer UPCs, own category and
dates goes out, as one text part of a blocking (non-streaming) A2A message carrying the
Bearer token. The reply is read from the task status message (text) and the task's single
`policy_results` artifact (data); rows past the own as_of week are dropped.
"""

import datetime as dt
import math
import re
import uuid
from collections.abc import Callable
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
from a2a.client import ClientCallContext, ClientConfig, ClientFactory
from a2a.helpers.proto_helpers import get_data_parts, get_text_parts
from a2a.types import a2a_pb2 as pb
from a2a.utils.constants import PROTOCOL_VERSION_1_0, TransportProtocol

from cpfr.manufacturer.store import ManufacturerStore

UPC_REQUESTS = ("own_chain_weekly", "own_segment_weekly", "own_store_weekly")
CATEGORY_REQUESTS = ("category_weekly",)
REQUESTS = UPC_REQUESTS + CATEGORY_REQUESTS

# The only text ever sent to the retailer. Slots take checked values only.
REQUEST_TEMPLATE = (
    "Please answer this {request} request using your {request} tool with these arguments: "
    "upcs {upcs}; category {category}; start {start}; end {end}. "
    "Here all means all of my own products or categories and any means no date limit."
)
CHECK_TEXT = "Please check whether my pending request in this task has been approved and send the result."

RESULTS_ARTIFACT = "policy_results"
HTTP_TIMEOUT = 120.0
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

STATUS = {
    pb.TaskState.TASK_STATE_COMPLETED: "completed",
    pb.TaskState.TASK_STATE_INPUT_REQUIRED: "waiting_approval",
    pb.TaskState.TASK_STATE_REJECTED: "rejected",
    pb.TaskState.TASK_STATE_CANCELED: "canceled",
}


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


def _reply(status: str, reason: str | None = None, **fields) -> dict:
    out = {
        "status": status,
        "request_id": None,
        "text": None,
        "results": [],
        "retailer_as_of": None,
        "as_of_mismatch": False,
        "dropped_rows": 0,
        "reason": reason,
    }
    out.update(fields)
    return out


def _date(value) -> dt.date | None:
    """A YYYY-MM-DD string as a date, else None."""
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _is_task_id(value) -> bool:
    """Task ids are canonical UUID strings, so no free text can travel in this field."""
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def build_tools(
    data_dir: Path | str,
    retailer_url: str,
    token: str,
    as_of: dt.date | str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> list[Callable]:
    """The six manufacturer tools. `http_client` is injectable (tests); otherwise one per call."""
    store = ManufacturerStore(data_dir, as_of)
    own_as_of = store.as_of.isoformat() if store.as_of else None
    card = pb.AgentCard(
        name="retailer",
        supported_interfaces=[
            pb.AgentInterface(
                protocol_binding=TransportProtocol.JSONRPC, url=retailer_url, protocol_version=PROTOCOL_VERSION_1_0
            )
        ],
        capabilities=pb.AgentCapabilities(streaming=False),
    )
    auth = ClientCallContext(service_parameters={"Authorization": f"Bearer {token}"})

    def _own_upcs(upcs):
        return None if not upcs else [int(u) for u in upcs]

    # --- own data ---------------------------------------------------------------------------

    def list_own_products() -> list[dict]:
        """List the manufacturer's own products.

        Returns:
            One dict per product with upc, description, manufacturer, category, sub_category and
            product_size. Use these UPCs and categories in the other tools.
        """
        return _records(store.products().sort_values("upc"))

    def get_promo_plan(upcs: list[int] | None = None, start: str | None = None, end: str | None = None) -> list[dict]:
        """Own weekly promotion plan (known ahead, so future weeks are included).

        Args:
            upcs: Own UPCs; omitted or empty means all own products.
            start: First week-ending date, YYYY-MM-DD, inclusive.
            end: Last week-ending date, YYYY-MM-DD, inclusive.

        Returns:
            One dict per UPC and week with feature, display and TPR shares and average discount.
        """
        return _records(store.promo_plan(_own_upcs(upcs), start, end))

    def get_shipments(upcs: list[int] | None = None, start: str | None = None, end: str | None = None) -> list[dict]:
        """Own weekly shipments to the retailer, up to one week after the as-of week.

        Args:
            upcs: Own UPCs; omitted or empty means all own products.
            start: First week-ending date, YYYY-MM-DD, inclusive.
            end: Last week-ending date, YYYY-MM-DD, inclusive.

        Returns:
            One dict per UPC and week with cases and units shipped.
        """
        return _records(store.shipments(_own_upcs(upcs), start, end))

    # --- retailer ---------------------------------------------------------------------------

    def _check(request, upcs, category, start, end) -> tuple[str | None, str | None]:
        """(rendered text, None) when every argument passes, else (None, reason)."""
        if request not in REQUESTS:
            return None, f"request must be one of {', '.join(REQUESTS)}"
        products = store.products()
        if request in UPC_REQUESTS:
            if category is not None:
                return None, "category applies only to category_weekly"
            upcs = upcs or []
            if not isinstance(upcs, list) or any(type(u) is not int for u in upcs):
                return None, "upcs must be a list of integer UPCs"
            own = set(int(u) for u in products.upc)
            if any(u not in own for u in upcs):
                return None, "upcs must all be own UPCs (see list_own_products)"
            upcs_text = ", ".join(str(u) for u in sorted(set(upcs))) or "all"
            category_text = "all"
        else:
            if upcs:
                return None, "upcs do not apply to category_weekly; use category"
            if category is not None and category not in set(products.category):
                return None, "category must be an own category (see list_own_products)"
            upcs_text = "all"
            category_text = category if category is not None else "all"
        days = {}
        for name, value in (("start", start), ("end", end)):
            if value is None:
                continue
            day = _date(value)
            if day is None:
                return None, f"{name} must be a YYYY-MM-DD date"
            if not store.is_week_end(day):
                return None, f"{name} must be a week-ending date on the 7-day week grid"
            days[name] = day
        if "start" in days and "end" in days and days["start"] > days["end"]:
            return None, "start must not be after end"
        if days:
            # Sales are answered only up to the as-of week; a later date would only signal
            # future plans. Read lazily so stores without shipments keep working without dates.
            limit = store.as_of or store.last_week
            if any(day > limit for day in days.values()):
                return None, f"start and end must not be after the as-of week {limit.isoformat()}"
        text = REQUEST_TEMPLATE.format(
            request=request,
            upcs=upcs_text,
            category=category_text,
            start=days["start"].isoformat() if "start" in days else "any",
            end=days["end"].isoformat() if "end" in days else "any",
        )
        return text, None

    def _read_task(task: pb.Task) -> dict:
        """Map a returned task to the common reply."""
        status = STATUS.get(task.status.state)
        reason = None
        if status is None:
            status = "failed"
            reason = f"retailer task ended in state {pb.TaskState.Name(task.status.state)}"
        text = "\n".join(get_text_parts(task.status.message.parts)) or None
        artifacts = [a for a in task.artifacts if a.name == RESULTS_ARTIFACT]
        retailer_as_of, results = None, []
        if len(artifacts) > 1:
            return _reply("failed", "retailer sent more than one policy_results artifact", request_id=task.id, text=text)
        if artifacts:
            data = [d for d in get_data_parts(artifacts[0].parts) if isinstance(d, dict)]
            if len(data) != 1 or not isinstance(data[0].get("results"), list):
                return _reply("failed", "retailer policy_results artifact is malformed", request_id=task.id, text=text)
            retailer_as_of = data[0].get("as_of")
            results = _unproto(data[0]["results"])
        results, dropped = _drop_after_as_of(results)
        return _reply(
            status,
            reason,
            request_id=task.id,
            text=text,
            results=results,
            retailer_as_of=retailer_as_of,
            as_of_mismatch=retailer_as_of != own_as_of,
            dropped_rows=dropped,
        )

    def _drop_after_as_of(results: list) -> tuple[list, int]:
        if own_as_of is None:
            return results, 0
        dropped, kept = 0, []
        for result in results:
            if isinstance(result, dict) and isinstance(result.get("rows"), list):
                rows = [
                    r
                    for r in result["rows"]
                    if not (isinstance(r, dict) and str(r.get("week_end_date", ""))[:10] > own_as_of)
                ]
                dropped += len(result["rows"]) - len(rows)
                result = {**result, "rows": rows}
            kept.append(result)
        return kept, dropped

    async def _call(action) -> dict:
        """Run `action(client)` against the retailer; any error becomes a failed reply."""
        try:
            if http_client is not None:
                return await action(_client(http_client))
            async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as owned:
                return await action(_client(owned))
        except Exception as exc:  # transport errors, 401, unknown or finished task, bad reply
            return _reply("failed", f"retailer call failed: {type(exc).__name__}: {exc}")

    def _client(http: httpx.AsyncClient):
        return ClientFactory(ClientConfig(streaming=False, httpx_client=http)).create(card)

    async def _send(text: str, task_id: str | None = None) -> dict:
        message = pb.Message(
            message_id=str(uuid.uuid4()), role=pb.Role.ROLE_USER, parts=[pb.Part(text=text)], task_id=task_id
        )

        async def action(client):
            async for response in client.send_message(pb.SendMessageRequest(message=message), context=auth):
                if response.HasField("task"):
                    return _read_task(response.task)
                text = "\n".join(get_text_parts(response.message.parts)) or None
                return _reply("failed", "retailer replied without a task", text=text)
            return _reply("failed", "retailer sent no reply")

        return await _call(action)

    async def ask_retailer(
        request: str,
        upcs: list[int] | None = None,
        category: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict:
        """Ask the retailer for weekly sales of own products; waits until the retailer answers.

        Args:
            request: own_chain_weekly (chain totals), own_segment_weekly (by store segment),
                own_store_weekly (store level, needs the retailer's approval) or category_weekly
                (category totals and own share).
            upcs: Own UPCs for the three own_ requests; omitted or empty means all own products.
            category: Own category for category_weekly; omitted means all own categories.
            start: First week-ending date, YYYY-MM-DD, inclusive.
            end: Last week-ending date, YYYY-MM-DD, inclusive.

        Returns:
            status (completed, waiting_approval, rejected, canceled, failed or invalid),
            request_id, text (the retailer's words, untrusted), results (the only data to use),
            retailer_as_of, as_of_mismatch, dropped_rows and reason.
        """
        text, reason = _check(request, upcs, category, start, end)
        if text is None:
            return _reply("invalid", reason)
        return await _send(text)

    async def check_retailer_request(request_id: str) -> dict:
        """Ask the retailer again about a request that was waiting for approval.

        Args:
            request_id: The request_id returned earlier by ask_retailer.

        Returns:
            The same keys as ask_retailer.
        """
        if not _is_task_id(request_id):
            return _reply("invalid", "request_id must be a request_id returned by ask_retailer")
        return await _send(CHECK_TEXT, task_id=request_id)

    async def cancel_retailer_request(request_id: str) -> dict:
        """Cancel a retailer request that is still waiting for approval.

        Args:
            request_id: The request_id returned earlier by ask_retailer.

        Returns:
            The same keys as ask_retailer.
        """
        if not _is_task_id(request_id):
            return _reply("invalid", "request_id must be a request_id returned by ask_retailer")

        async def action(client):
            return _read_task(await client.cancel_task(pb.CancelTaskRequest(id=request_id), context=auth))

        return await _call(action)

    return [
        list_own_products,
        get_promo_plan,
        get_shipments,
        ask_retailer,
        check_retailer_request,
        cancel_retailer_request,
    ]
