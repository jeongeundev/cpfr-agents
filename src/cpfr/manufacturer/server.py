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

Every response carries one `policy_results` artifact holding the configured as-of week and
every request-tool result of the task.

Run: python -m cpfr.manufacturer.server (env CPFR_DATA_DIR, CPFR_AS_OF, CPFR_MODEL,
CPFR_PARTNER_TOKENS, CPFR_HOST, CPFR_PORT).
"""

import contextlib
import datetime as dt
import hmac
import json
import logging
import os
import sys
from pathlib import Path

import uvicorn
from a2a.auth.user import User
from a2a.helpers.proto_helpers import get_text_parts, new_data_part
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

from cpfr.manufacturer import audit, policy, responder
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
        return [policy._parse_upc(u) for u in value]
    except (ValueError, TypeError):
        return []


def _wire_date(value) -> str | None:
    """A YYYY-MM-DD date string, or None when omitted or unparseable."""
    try:
        parsed = policy._parse_date(value)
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


class ResponderExecutor(AgentExecutor):
    """Runs the responder agent for the partner retailer, one model turn per task."""

    def __init__(self, partner: str, data_dir: Path | str, as_of: dt.date | str | None, model: str | BaseLlm):
        configured = ManufacturerStore(data_dir, as_of).as_of
        self.as_of_text = configured.isoformat() if configured else None
        agent = responder.build_responder_agent(partner, data_dir, as_of, model)
        self._partner = partner
        self._runner = InMemoryRunner(agent=agent, app_name=APP_NAME)

    async def _end(self, updater: TaskUpdater, end, results: list[dict], text: str) -> None:
        payload = {"as_of": self.as_of_text, "results": [_wire_item(r) for r in results]}
        await updater.add_artifact([new_data_part(payload)], artifact_id=ARTIFACT_ID, name=ARTIFACT_NAME)
        await end(updater.new_agent_message([pb.Part(text=text)]))

    async def execute(self, context: RequestContext, event_queue) -> None:
        if context.current_task is not None:
            # No task ever waits, so a follow-up only reaches here for a task still running.
            updater = TaskUpdater(event_queue, context.task_id, context.current_task.context_id)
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
