"""The manufacturer responder published as an A2A server (JSON-RPC, A2A 1.0) for one retailer.

The manufacturer's data (shipments are this chain's sales rounded up to cases, plan shares are
shares of this chain's selling stores) derive from one retailer's sales, so the server answers
exactly one partner: the token file must hold exactly one {token: retailer name} entry, else
the server does not start.

Layers, outermost first:
- `_BearerAuth` (ASGI): every call except GET of the public agent card needs
  `Authorization: Bearer <token>`, compared in constant time. A missing or wrong token gets
  HTTP 401 and a deny/unauthenticated audit line before anything else runs. Token values are
  never logged or recorded.
- `_PartnerContextBuilder`: the call context's user is the token's retailer, nothing from the
  message. Requested extensions are dropped and the Authorization header is not kept in the
  context state (which the SDK may log).
- a2a-sdk `DefaultRequestHandler` over an `InMemoryTaskStore`. Push notifications,
  streaming/subscribe, the extended card and the v0.3 compatibility layer are off.
- `ResponderExecutor`: runs the responder agent (`build_responder_agent`) through one ADK
  runner, with an ADK session per A2A context id. Only the text parts of a message reach the
  model; a message without text fails without running the model. There is no waiting state:
  every task ends completed or failed, and a message to a finished task is an error.

Every response to a message without a consensus part carries one `policy_results` artifact
holding the configured as-of week and every request-tool result of the task.

Consensus receive path: a message whose only part is a `cpfr.consensus.v1` data part never
reaches the model. Code checks it (format, own products, as-of week, cell set, the manufacturer
forecast recomputed with `cpfr.manufacturer.forecast`, duplicate run), stores it as
<data_dir>/manufacturer/consensus/<run_id>.json, writes one `consensus_receive` audit line and
answers with one `consensus_receipt` artifact (completed when stored, failed when refused). A
consensus part mixed with other parts, or sent to an existing task, is refused the same way.

Run: python -m cpfr.manufacturer.server (env CPFR_DATA_DIR, CPFR_AS_OF, CPFR_MODEL,
CPFR_PARTNER_TOKENS, CPFR_HOST, CPFR_PORT).
"""

import contextlib
import datetime as dt
import hmac
import json
import logging
import math
import os
import sys
import uuid
from pathlib import Path

import uvicorn
from a2a.auth.user import User
from a2a.helpers.proto_helpers import get_data_parts, get_text_parts, new_data_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.context import ServerCallContext
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import ServerCallContextBuilder, create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import a2a_pb2 as pb
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH, PROTOCOL_VERSION_1_0, TransportProtocol
from a2a.utils.errors import TaskNotCancelableError
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import InMemoryRunner
from google.genai import types
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse

from cpfr.manufacturer import audit, forecast, policy, responder
from cpfr.manufacturer.agent import DEFAULT_MODEL
from cpfr.manufacturer.store import ManufacturerStore

logger = logging.getLogger(__name__)

APP_NAME = "cpfr_manufacturer"
ARTIFACT_NAME = "policy_results"
ARTIFACT_ID = "policy_results"
PARTNER_SCOPE_KEY = "cpfr.partner"
DEFAULT_HOST = "localhost"
DEFAULT_PORT = 8002

# Fixed texts written by code.
TEXT_NO_TEXT = "Only text messages are accepted. Please send the request as text."
TEXT_TURN_FAILED = "The request could not be processed."
TEXT_NO_ANSWER = "The request was processed; see the policy_results table."
TEXT_CONSENSUS_STORED = "The consensus result was stored; see the consensus_receipt."
TEXT_CONSENSUS_REFUSED = "The consensus result was refused; see the consensus_receipt."

CONSENSUS_KIND = "cpfr.consensus.v1"
CONSENSUS_REQUEST = "consensus_receive"
RECEIPT_NAME = "consensus_receipt"
RECEIPT_ID = "consensus_receipt"


# --- tokens and authentication --------------------------------------------------------------


def tokens_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "manufacturer" / "partners.json"


def _check_tokens(tokens, source) -> dict[str, str]:
    if not isinstance(tokens, dict) or len(tokens) != 1:
        raise RuntimeError(f"partner tokens must hold exactly one retailer: {source}")
    [(token, name)] = tokens.items()
    if not (isinstance(token, str) and token.strip() and isinstance(name, str) and name.strip()):
        raise RuntimeError(f"partner tokens must map a non-empty token string to a name: {source}")
    return dict(tokens)


def load_tokens(path: Path | str) -> dict[str, str]:
    """Read {token: retailer name} with exactly one entry; anything else raises RuntimeError."""
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RuntimeError(f"partner token file not found: {path}") from None
    except (OSError, ValueError) as e:
        raise RuntimeError(f"partner token file unreadable: {path} ({type(e).__name__})") from None
    return _check_tokens(raw, path)


class _BearerAuth:
    """ASGI middleware: accept the one partner token or answer 401 (audited)."""

    def __init__(self, app, token: str, partner: str, data_dir: Path | str, as_of: str | None):
        self.app = app
        self._token = token.encode("utf-8")
        self._partner = partner
        self._data_dir = data_dir
        self._as_of = as_of

    def _authenticated(self, scope) -> bool:
        values = [v for k, v in scope.get("headers", []) if k.lower() == b"authorization"]
        if len(values) != 1:
            return False
        scheme, _, token = values[0].decode("latin-1").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return False
        return hmac.compare_digest(token.encode("utf-8"), self._token)

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "http" and scope["method"] in ("GET", "HEAD") and scope["path"] == AGENT_CARD_WELL_KNOWN_PATH:
            await self.app(scope, receive, send)
            return
        scope.pop(PARTNER_SCOPE_KEY, None)
        if not self._authenticated(scope):
            audit.record(self._data_dir, requester=None, as_of=self._as_of, request=None, params={},
                         decision="deny", reason="unauthenticated", rows=0)
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            response = JSONResponse({"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
            await response(scope, receive, send)
            return
        scope[PARTNER_SCOPE_KEY] = self._partner
        await self.app(scope, receive, send)


class _Partner(User):
    def __init__(self, name: str):
        self._name = name

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def user_name(self) -> str:
        return self._name


class _PartnerContextBuilder(ServerCallContextBuilder):
    """Call context whose user is the partner retailer; no extensions, no Authorization header."""

    def build(self, request) -> ServerCallContext:
        partner = request.scope.get(PARTNER_SCOPE_KEY)
        if not partner:
            raise PermissionError("request reached the A2A handler without an authenticated partner")
        headers = {k: v for k, v in request.headers.items() if k.lower() != "authorization"}
        return ServerCallContext(user=_Partner(partner), state={"headers": headers}, requested_extensions=set())


# --- executor -------------------------------------------------------------------------------


def _wire_upcs(value) -> list[int]:
    """UPCs as ints in the given order; [] when omitted or when any UPC cannot be parsed."""
    if not isinstance(value, (list, tuple)):
        return []
    try:
        return [policy.parse_upc(u) for u in value]
    except (ValueError, TypeError):
        return []


def _wire_date(value) -> str | None:
    """A YYYY-MM-DD date string, or None when omitted or unparseable."""
    try:
        parsed = policy.parse_date(value)
    except (ValueError, TypeError):
        return None
    return parsed.isoformat() if parsed else None


def _wire_item(item: dict) -> dict:
    """A request-tool result in wire form: params normalized field by field.

    The wire contract allows only a list of int UPCs and null or YYYY-MM-DD dates, so each
    field that cannot be parsed the way the policy parses it (e.g. start "any", upcs "all")
    is sent as its empty value ([] or null); the other fields keep their parsed values. Such
    requests are deny/invalid_request with no rows. The audit log keeps params as received.
    """
    params = item["params"]
    return {**item, "params": {"upcs": _wire_upcs(params.get("upcs")), "start": _wire_date(params.get("start")),
                               "end": _wire_date(params.get("end"))}}


# --- consensus receive ----------------------------------------------------------------------

_TOP_KEYS = {"kind", "run_id", "as_of", "created_at", "params", "cells", "retailer_evidence"}
_PARAMS_KEYS = {"diff_threshold", "promo_threshold"}
_CELL_KEYS = {"upc", "week_end_date", "retailer_forecast", "manufacturer_forecast", "rel_diff", "flagged",
              "consensus", "source"}
_CELL_NUMBERS = ("retailer_forecast", "manufacturer_forecast", "rel_diff", "consensus")
_EVIDENCE_KEYS = {"upc", "baseline_units", "weeks"}
_EVIDENCE_WEEK_KEYS = {"week_end_date", "units"}
_SOURCES = {"average", "manufacturer", "retailer"}


class _Refused(Exception):
    """A consensus message refused with a deny reason."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def consensus_dir(data_dir: Path | str) -> Path:
    return Path(data_dir) / "manufacturer" / "consensus"


def _is_consensus(value) -> bool:
    return isinstance(value, dict) and value.get("kind") == CONSENSUS_KIND


def _record(value, keys: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("unexpected keys")
    return value


def _list(value) -> list:
    if not isinstance(value, list):
        raise ValueError("not a list")
    return value


def _number(value) -> float:
    """A finite number >= 0; bool is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(value)
    return value


def _count(value) -> int:
    """An int >= 0; protobuf sends every number as a double, so integral doubles become ints."""
    value = _number(value)
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(value)
        value = int(value)
    return value


def _day(value) -> str:
    if policy.parse_date(value) is None:
        raise ValueError(value)
    return value


def _run_id(value) -> str | None:
    """The run id when it is a UUID in canonical form (it names a file), else None."""
    if not isinstance(value, str):
        return None
    try:
        return value if str(uuid.UUID(value)) == value else None
    except ValueError:
        return None


def _parse_consensus(msg) -> dict:
    """The message with integral counts as ints; ValueError when it breaks the wire format."""
    msg = dict(_record(msg, _TOP_KEYS))
    if msg["kind"] != CONSENSUS_KIND or _run_id(msg["run_id"]) is None:
        raise ValueError("kind or run_id")
    if msg["as_of"] is not None:
        _day(msg["as_of"])
    created = msg["created_at"]
    if not isinstance(created, str) or dt.datetime.fromisoformat(created).utcoffset() != dt.timedelta(0):
        raise ValueError("created_at")
    for value in _record(msg["params"], _PARAMS_KEYS).values():
        if not 0 < _number(value) <= 1:
            raise ValueError(value)
    cells = []
    for cell in _list(msg["cells"]):
        cell = dict(_record(cell, _CELL_KEYS))
        cell["upc"] = _count(cell["upc"])
        _day(cell["week_end_date"])
        for key in _CELL_NUMBERS:
            _number(cell[key])
        if not isinstance(cell["flagged"], bool) or cell["source"] not in _SOURCES:
            raise ValueError("flagged or source")
        cells.append(cell)
    evidence = []
    for item in _list(msg["retailer_evidence"]):
        item = dict(_record(item, _EVIDENCE_KEYS))
        item["upc"] = _count(item["upc"])
        _number(item["baseline_units"])
        weeks = []
        for week in _list(item["weeks"]):
            week = dict(_record(week, _EVIDENCE_WEEK_KEYS))
            _day(week["week_end_date"])
            week["units"] = _count(week["units"])
            weeks.append(week)
        item["weeks"] = weeks
        evidence.append(item)
    msg["params"] = dict(msg["params"])
    msg["cells"], msg["retailer_evidence"] = cells, evidence
    return msg


def _readable_cells(msg) -> tuple[dict, int]:
    """Audit params {upcs, start, end} and rows from the cells, as far as they can be read."""
    try:
        parsed = _parse_consensus(msg)
    except (ValueError, TypeError):
        parsed = None
    cells = parsed["cells"] if parsed else (msg.get("cells") if isinstance(msg, dict) else None)
    if not isinstance(cells, list):
        return {"upcs": None, "start": None, "end": None}, 0
    upcs, weeks = set(), set()
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        with contextlib.suppress(ValueError, TypeError):
            upcs.add(_count(cell.get("upc")))
        with contextlib.suppress(ValueError, TypeError):
            weeks.add(_day(cell.get("week_end_date")))
    params = {"upcs": sorted(upcs) or None, "start": min(weeks, default=None), "end": max(weeks, default=None)}
    return params, len(cells) if parsed else 0


class ResponderExecutor(AgentExecutor):
    """Runs the responder agent for the partner retailer, one model turn per task."""

    def __init__(self, partner: str, data_dir: Path | str, as_of: dt.date | str | None, model: str | BaseLlm):
        self._store = ManufacturerStore(data_dir, as_of)
        configured = self._store.as_of
        self.as_of_text = configured.isoformat() if configured else None
        agent = responder.build_responder_agent(partner, data_dir, as_of, model)
        self._partner = partner
        self._data_dir = data_dir
        self._runner = InMemoryRunner(agent=agent, app_name=APP_NAME)

    async def _end(self, updater: TaskUpdater, end, results: list[dict], text: str) -> None:
        payload = {"as_of": self.as_of_text, "results": [_wire_item(r) for r in results]}
        await updater.add_artifact([new_data_part(payload)], artifact_id=ARTIFACT_ID, name=ARTIFACT_NAME)
        await end(updater.new_agent_message([pb.Part(text=text)]))

    def _check_consensus(self, msg: dict) -> dict:
        """The parsed message when every receive check passes; raises _Refused otherwise."""
        try:
            parsed = _parse_consensus(msg)
        except (ValueError, TypeError):
            raise _Refused("invalid_request") from None
        # A stored run is judged before any content check; _store_consensus still guards races.
        if (consensus_dir(self._data_dir) / f"{parsed['run_id']}.json").exists():
            raise _Refused("duplicate_run")
        own = {int(u) for u in self._store.products().upc}
        seen = [c["upc"] for c in parsed["cells"]] + [e["upc"] for e in parsed["retailer_evidence"]]
        if not set(seen) <= own:
            raise _Refused("not_own_product")
        if parsed["as_of"] != self.as_of_text:
            raise _Refused("as_of_mismatch")
        effective = self._store.as_of or self._store.last_week
        weeks = [(effective + dt.timedelta(days=7 * k)).isoformat() for k in range(1, forecast.HORIZON_WEEKS + 1)]
        keys = [(c["upc"], c["week_end_date"]) for c in parsed["cells"]]
        if len(keys) != len(set(keys)) or set(keys) != {(u, w) for u in own for w in weeks}:
            raise _Refused("invalid_request")
        frame = forecast.forecast(self._store.shipments(), self._store.promo_plan(), sorted(own), effective)
        expected = {(int(r.upc), r.week_end_date.date().isoformat()): float(r.forecast_units)
                    for r in frame.itertuples()}
        for cell in parsed["cells"]:
            want = expected.get((cell["upc"], cell["week_end_date"]))
            if want is None or not math.isclose(cell["manufacturer_forecast"], want, rel_tol=1e-9):
                raise _Refused("forecast_mismatch")
        return parsed

    def _store_consensus(self, parsed: dict) -> Path:
        """Write the message plus received_at to a new file; raises _Refused on an existing run."""
        folder = consensus_dir(self._data_dir)
        folder.mkdir(exist_ok=True)  # no parents: a missing manufacturer dir raises
        path = folder / f"{parsed['run_id']}.json"
        body = json.dumps({**parsed, "received_at": dt.datetime.now(dt.UTC).isoformat()}, ensure_ascii=False,
                          allow_nan=False)
        try:
            with open(path, "x", encoding="utf-8") as f:  # exclusive create: never overwrite a run
                try:
                    f.write(body)
                except BaseException:
                    f.close()
                    path.unlink(missing_ok=True)
                    raise
        except FileExistsError:
            raise _Refused("duplicate_run") from None
        return path

    async def _receive_consensus(self, updater: TaskUpdater, msg, *, acceptable: bool) -> None:
        """The consensus receive path; the model is never called here.

        On success the file is written first and the allow audit line second; if that audit
        write fails the file is removed and the task fails. Any unexpected error (unreadable
        store, audit failure) fails the task without a receipt, so it never reports allow.
        """
        params, rows = _readable_cells(msg)
        run_id = _run_id(msg.get("run_id")) if acceptable else None
        path = None
        try:
            try:
                if not acceptable:
                    raise _Refused("invalid_request")
                path = self._store_consensus(self._check_consensus(msg))
                decision, reason = "allow", "ok"
            except _Refused as refused:
                decision, reason = "deny", refused.reason
            audit.record(self._data_dir, requester=self._partner, as_of=self.as_of_text, request=CONSENSUS_REQUEST,
                         params=params, decision=decision, reason=reason, rows=rows)
        except Exception:
            logger.exception("consensus receive failed for task %s", updater.task_id)
            if path is not None:
                path.unlink(missing_ok=True)
            await updater.failed(updater.new_agent_message([pb.Part(text=TEXT_TURN_FAILED)]))
            return
        receipt = {"run_id": run_id, "decision": decision, "reason": reason}
        await updater.add_artifact([new_data_part(receipt)], artifact_id=RECEIPT_ID, name=RECEIPT_NAME)
        allowed = decision == "allow"
        end, text = (updater.complete, TEXT_CONSENSUS_STORED) if allowed else (updater.failed, TEXT_CONSENSUS_REFUSED)
        await end(updater.new_agent_message([pb.Part(text=text)]))

    async def execute(self, context: RequestContext, event_queue) -> None:
        parts = context.message.parts if context.message else []
        consensus = [d for d in get_data_parts(parts) if _is_consensus(d)]
        if context.current_task is not None:
            # No task ever waits, so a follow-up only reaches here for a task still running.
            updater = TaskUpdater(event_queue, context.task_id, context.current_task.context_id)
            if consensus:
                await self._receive_consensus(updater, consensus[0], acceptable=False)
            else:
                await self._end(updater, updater.failed, [], TEXT_TURN_FAILED)
            return
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        await event_queue.enqueue_event(
            pb.Task(
                id=context.task_id,
                context_id=context.context_id,
                status=pb.TaskStatus(state=pb.TaskState.TASK_STATE_SUBMITTED),
                history=[context.message] if context.message else [],
            )
        )
        if consensus:
            # Only a message whose single part is the consensus data part is accepted.
            await self._receive_consensus(updater, consensus[0], acceptable=len(parts) == 1)
            return
        # Only text parts reach the model; data, tool-call and file parts are dropped.
        text = "\n".join(get_text_parts(context.message.parts) if context.message else []).strip()
        if not text:
            await self._end(updater, updater.failed, [], TEXT_NO_TEXT)
            return
        answer: list[str] = []
        results: list[dict] = []
        try:
            session = await self._runner.session_service.get_session(
                app_name=APP_NAME, user_id=self._partner, session_id=context.context_id
            ) or await self._runner.session_service.create_session(
                app_name=APP_NAME, user_id=self._partner, session_id=context.context_id
            )
            with responder.task_results() as results:
                message = types.Content(role="user", parts=[types.Part(text=text)])
                async for event in self._runner.run_async(
                    user_id=self._partner, session_id=session.id, new_message=message
                ):
                    if event.author != "user" and event.is_final_response() and event.content:
                        answer.extend(p.text for p in event.content.parts or [] if p.text and not p.thought)
        except Exception:
            logger.exception("manufacturer turn failed for task %s", context.task_id)
            await self._end(updater, updater.failed, results, TEXT_TURN_FAILED)
            return
        await self._end(updater, updater.complete, results, "\n".join(answer).strip() or TEXT_NO_ANSWER)

    async def cancel(self, context: RequestContext, event_queue) -> None:
        """Tasks end completed or failed only; a cancel is refused."""
        raise TaskNotCancelableError()


# --- card and app ---------------------------------------------------------------------------

SKILLS = [
    (policy.PROMO_PLAN, "Weekly promotion plan",
     "Weekly promotion plan of the manufacturer's products at this retailer, up to 13 weeks ahead."),
    (policy.SHIPMENTS, "Weekly shipments",
     "Weekly shipments of the manufacturer's products to this retailer, up to the as-of week."),
    (policy.FORECAST, "Weekly demand forecast",
     "Weekly unit demand forecast of the manufacturer's products for the 13 weeks after the as-of week."),
]


def build_card(url: str) -> pb.AgentCard:
    """The public agent card: what can be asked and how to authenticate. No data values."""
    return pb.AgentCard(
        name="Manufacturer data agent",
        description=(
            "A consumer goods manufacturer's data agent for collaborative forecasting with its retail partner. "
            "Answers contain only results that pass the manufacturer's export policy, as a policy_results table "
            "next to the text."
        ),
        version="1.0.0",
        supported_interfaces=[
            pb.AgentInterface(url=url, protocol_binding=TransportProtocol.JSONRPC, protocol_version=PROTOCOL_VERSION_1_0)
        ],
        capabilities=pb.AgentCapabilities(streaming=False, push_notifications=False, extended_agent_card=False),
        security_schemes={
            "partnerToken": pb.SecurityScheme(
                http_auth_security_scheme=pb.HTTPAuthSecurityScheme(
                    scheme="Bearer", description="Partner token issued by the manufacturer to its retail partner."
                )
            )
        },
        security_requirements=[pb.SecurityRequirement(schemes={"partnerToken": pb.StringList(list=[])})],
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain", "application/json"],
        skills=[pb.AgentSkill(id=sid, name=name, description=desc, tags=["cpfr"]) for sid, name, desc in SKILLS],
    )


def _drain_on_shutdown(handler: DefaultRequestHandler):
    """Lifespan that only drains running tasks at shutdown; routes never depend on it."""

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        yield
        await handler.aclose()

    return lifespan


def create_app(
    data_dir: Path | str,
    as_of: dt.date | str | None = None,
    model: str | BaseLlm = DEFAULT_MODEL,
    tokens: dict[str, str] | Path | str | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> Starlette:
    """The manufacturer A2A app. `tokens` is a one-entry {token: retailer} dict or a token-file
    path (default <data_dir>/manufacturer/partners.json); anything else -> RuntimeError.

    Routes are mounted directly (no lifespan needed).
    `app.state.request_handler.aclose()` drains running tasks on shutdown.
    """
    if isinstance(tokens, dict):
        tokens = _check_tokens(tokens, "tokens argument")
    else:
        tokens = load_tokens(tokens if tokens is not None else tokens_path(data_dir))
    [(token, partner)] = tokens.items()
    executor = ResponderExecutor(partner, data_dir, as_of, model)
    card = build_card(f"http://{host}:{port}/")
    handler = DefaultRequestHandler(agent_executor=executor, task_store=InMemoryTaskStore(), agent_card=card)
    routes = [
        *create_agent_card_routes(card),
        *create_jsonrpc_routes(handler, rpc_url="/", context_builder=_PartnerContextBuilder(), enable_v0_3_compat=False),
    ]
    app = Starlette(
        routes=routes,
        middleware=[Middleware(_BearerAuth, token=token, partner=partner, data_dir=data_dir, as_of=executor.as_of_text)],
        lifespan=_drain_on_shutdown(handler),
    )
    app.state.request_handler = handler
    return app


def main() -> int:
    data_dir = os.environ.get("CPFR_DATA_DIR", "data")
    token_file = os.environ.get("CPFR_PARTNER_TOKENS") or tokens_path(data_dir)
    host = os.environ.get("CPFR_HOST", DEFAULT_HOST)
    port = int(os.environ.get("CPFR_PORT", DEFAULT_PORT))
    try:
        app = create_app(
            data_dir,
            as_of=os.environ.get("CPFR_AS_OF") or None,
            model=os.environ.get("CPFR_MODEL", DEFAULT_MODEL),
            tokens=token_file,
            host=host,
            port=port,
        )
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    uvicorn.run(app, host=host, port=port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
