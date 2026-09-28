"""The retailer agent published as an A2A server (JSON-RPC, A2A 1.0) for several manufacturers.

Layers, outermost first:
- `_BearerAuth` (ASGI): every call except GET of the public agent card needs
  `Authorization: Bearer <token>`. The token maps to a requester (manufacturer name) by
  constant-time comparison; a missing or unknown token gets HTTP 401 and a deny/unauthenticated
  audit line before anything else runs. Token values are never logged or recorded.
- `_RequesterContextBuilder`: the call context's user is the token's requester, nothing from
  the message. Requested extensions are dropped and the Authorization header is not kept in
  the context state (which the SDK may log).
- a2a-sdk `DefaultRequestHandler` over an `InMemoryTaskStore` keyed by that requester, so
  get/send-to-task/cancel/list only ever see the caller's own tasks (another requester's task
  is "not found"). Push notifications, streaming/subscribe, the extended card and the v0.3
  compatibility layer are off.
- `RetailerExecutor`: runs the requester's own retailer agent (`build_agent`) through an ADK
  runner per requester, with ADK sessions keyed by (requester, context id). Only the text parts
  of a message reach the model. A follow-up message to a task waiting for approval never runs
  the model: code decides from the approval records alone. A cancel waits for the task's
  running turn or release to finish, then cancels every open approval record of the task.

Every response carries one `policy_results` artifact (same artifact id, replaced in place)
holding the server's as-of week and every request-tool result of the task so far.

Run: python -m cpfr.retailer.server (env CPFR_DATA_DIR, CPFR_AS_OF, CPFR_MODEL,
CPFR_PARTNER_TOKENS, CPFR_HOST, CPFR_PORT). Creating the app marks approval records left
open by an earlier server as abandoned.
"""

import asyncio
import contextlib
import dataclasses
import datetime as dt
import hashlib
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
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import InMemoryRunner
from google.genai import types
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse

from cpfr.retailer import approvals, audit, policy, tools
from cpfr.retailer.agent import DEFAULT_MODEL, build_agent
from cpfr.retailer.store import RetailerStore

logger = logging.getLogger(__name__)

APP_NAME = "cpfr_retailer"
ARTIFACT_NAME = "policy_results"
ARTIFACT_ID = "policy_results"
REQUESTER_SCOPE_KEY = "cpfr.requester"
DEFAULT_HOST = "localhost"
DEFAULT_PORT = 8001

# Fixed texts written by code (resume decisions never use model output).
TEXT_NO_TEXT = "Only text messages are accepted. Please send the request as text."
TEXT_TURN_FAILED = "The request could not be processed."
TEXT_NO_ANSWER = "The request was processed; see the policy_results table."
TEXT_WAITING = "The store-level request is still waiting for the retailer's approval. No store-level data was released."
TEXT_RELEASED = "The retailer approved the store-level request. The approved rows are in the policy_results table."
TEXT_REJECTED = "The retailer did not approve the store-level request. No store-level data was released."
TEXT_CANCELLED = "The request was cancelled. No store-level data was released."
TEXT_RELEASE_FAILED = "The approved store-level request could not be computed. No store-level data was released."
TEXT_LOST = "This task can no longer be resumed. Please send the request again."


# --- tokens and authentication --------------------------------------------------------------


def tokens_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "retailer" / "partners.json"


def load_tokens(path: Path | str) -> dict[str, str]:
    """Read {token: manufacturer name}. A missing, empty or malformed file raises RuntimeError."""
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RuntimeError(f"partner token file not found: {path}") from None
    except (OSError, ValueError) as e:
        raise RuntimeError(f"partner token file unreadable: {path} ({type(e).__name__})") from None
    if not isinstance(raw, dict) or not raw:
        raise RuntimeError(f"partner token file has no tokens: {path}")
    if not all(isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip() for k, v in raw.items()):
        raise RuntimeError(f"partner token file must map non-empty token strings to names: {path}")
    return dict(raw)


def _match_token(presented: str, tokens: dict[str, str]) -> str | None:
    """The requester for `presented`, comparing against every known token in constant time."""
    found = None
    given = presented.encode("utf-8")
    for token, requester in tokens.items():
        if hmac.compare_digest(given, token.encode("utf-8")):
            found = requester
    return found


class _BearerAuth:
    """ASGI middleware: resolve the requester from the Bearer token or answer 401 (audited)."""

    def __init__(self, app, tokens: dict[str, str], data_dir: Path | str, as_of: str | None):
        self.app = app
        self.tokens = tokens
        self.data_dir = data_dir
        self.as_of = as_of

    def _requester(self, scope) -> str | None:
        values = [v for k, v in scope.get("headers", []) if k.lower() == b"authorization"]
        if len(values) != 1:
            return None
        scheme, _, token = values[0].decode("latin-1").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return None
        return _match_token(token, self.tokens)

    def _audit_rejection(self) -> None:
        audit.record(
            self.data_dir,
            requester=None,
            as_of=self.as_of,
            request=None,
            params={},
            decision="deny",
            reason="unauthenticated",
            rows=0,
            suppressed_cells=None,
            suppressed_weeks=None,
        )

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        public_card = (
            scope["type"] == "http" and scope["method"] in ("GET", "HEAD") and scope["path"] == AGENT_CARD_WELL_KNOWN_PATH
        )
        if public_card:
            await self.app(scope, receive, send)
            return
        scope.pop(REQUESTER_SCOPE_KEY, None)
        requester = self._requester(scope)
        if requester is None:
            self._audit_rejection()
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            response = JSONResponse({"error": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
            await response(scope, receive, send)
            return
        scope[REQUESTER_SCOPE_KEY] = requester
        await self.app(scope, receive, send)


class _Requester(User):
    def __init__(self, name: str):
        self._name = name

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def user_name(self) -> str:
        return self._name


class _RequesterContextBuilder(ServerCallContextBuilder):
    """Call context whose user is the token's requester; no extensions, no Authorization header."""

    def build(self, request) -> ServerCallContext:
        requester = request.scope.get(REQUESTER_SCOPE_KEY)
        if not requester:
            raise PermissionError("request reached the A2A handler without an authenticated requester")
        headers = {k: v for k, v in request.headers.items() if k.lower() != "authorization"}
        return ServerCallContext(user=_Requester(requester), state={"headers": headers}, requested_extensions=set())


def _owner(context: ServerCallContext) -> str:
    """Task-store owner key: the authenticated requester, never an empty/anonymous scope."""
    return _requester_of(context)


def _requester_of(context: ServerCallContext) -> str:
    user = context.user
    if not isinstance(user, _Requester) or not user.is_authenticated or not user.user_name:
        raise PermissionError("no authenticated requester in the call context")
    return user.user_name


def _session_id(requester: str, context_id: str) -> str:
    """ADK session id for a requester's conversation; another requester's id never matches."""
    return hashlib.sha256(f"{requester}\0{context_id}".encode("utf-8")).hexdigest()


# --- executor -------------------------------------------------------------------------------


@dataclasses.dataclass
class _TaskRun:
    """Server-memory state of one requester's task.

    `lock` serialises a turn or resume against cancel: a cancel waits until the running turn
    (including every tool call it started) or release has finished, so no approval record can
    appear after the cancel sweep and released rows are always published with the task.
    """

    lock: asyncio.Lock = dataclasses.field(default_factory=asyncio.Lock)
    results: list[dict] = dataclasses.field(default_factory=list)
    cancelling: bool = False
    finished: bool = False


class RetailerExecutor(AgentExecutor):
    """Runs one requester's retailer agent per task turn and resolves approval waits by code."""

    def __init__(self, data_dir: Path | str, as_of: dt.date | str | None, model: str | BaseLlm):
        self._data_dir = data_dir
        self._as_of = as_of
        self._as_of_text = RetailerStore(data_dir, as_of).as_of
        self._as_of_text = self._as_of_text.isoformat() if self._as_of_text else None
        self._model = model
        self._runners: dict[str, InMemoryRunner] = {}
        # (requester, task id) -> state of tasks not yet ended (server memory only).
        self._runs: dict[tuple[str, str], _TaskRun] = {}

    def _runner(self, requester: str) -> InMemoryRunner:
        # One runner (and session store) per requester: another requester's sessions are not
        # even in the same store.
        runner = self._runners.get(requester)
        if runner is None:
            agent = build_agent(requester, self._data_dir, self._as_of, self._model)
            runner = self._runners[requester] = InMemoryRunner(agent=agent, app_name=APP_NAME)
        return runner

    def _records(self, requester: str, task_id: str) -> list[dict]:
        return [r for r in approvals.for_task(self._data_dir, task_id) if r["requester"] == requester]

    async def _publish(self, updater: TaskUpdater, results: list[dict]) -> None:
        payload = {"as_of": self._as_of_text, "results": results}
        await updater.add_artifact([new_data_part(payload)], artifact_id=ARTIFACT_ID, name=ARTIFACT_NAME)

    @staticmethod
    def _say(updater: TaskUpdater, text: str) -> pb.Message:
        return updater.new_agent_message([pb.Part(text=text)])

    @staticmethod
    def _owner_rejected(results: list[dict], records: list[dict]) -> None:
        """Replace needs_approval items whose record the owner rejected by deny/owner_rejected."""
        rejected = {r["approval_id"] for r in records if r["state"] == "rejected"}
        for i, item in enumerate(results):
            if item["decision"] == "needs_approval" and item["approval_id"] in rejected:
                results[i] = {**item, "decision": "deny", "reason": "owner_rejected", "rows": [],
                              "suppressed_cells": None, "suppressed_weeks": None}

    async def _finish(self, key, run: _TaskRun, end, updater: TaskUpdater, text: str) -> None:
        run.finished = True
        self._runs.pop(key, None)
        await end(self._say(updater, text))

    async def _cancel_now(self, key, run: _TaskRun, updater: TaskUpdater) -> None:
        """Cancel under the task lock: open records -> cancelled, publish the table, end canceled."""
        requester, task_id = key
        for record in self._records(requester, task_id):
            if record["state"] in approvals.OPEN_STATES:
                await asyncio.to_thread(
                    approvals.transition, self._data_dir, record["approval_id"], "cancelled",
                    reason="requester_cancelled",
                )
        await self._publish(updater, run.results)
        await self._finish(key, run, updater.cancel, updater, TEXT_CANCELLED)

    async def execute(self, context: RequestContext, event_queue) -> None:
        requester = _requester_of(context.call_context)
        key = (requester, context.task_id)
        if context.current_task is not None:
            # A follow-up may carry only the task id; the SDK then invents a fresh context id
            # for the message, so the task's own context id is used for its events.
            updater = TaskUpdater(event_queue, context.task_id, context.current_task.context_id)
            run = self._runs.get(key)
            if run is None:
                await self._publish(updater, [])
                await updater.failed(self._say(updater, TEXT_LOST))
                return
            async with run.lock:
                if not run.finished:
                    await self._resume(key, run, updater)
            return
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        run = self._runs.setdefault(key, _TaskRun())
        async with run.lock:
            if run.finished:
                return
            await event_queue.enqueue_event(
                pb.Task(
                    id=context.task_id,
                    context_id=context.context_id,
                    status=pb.TaskStatus(state=pb.TaskState.TASK_STATE_SUBMITTED),
                    history=[context.message] if context.message else [],
                )
            )
            await self._turn(key, run, context, updater)

    async def _turn(self, key, run: _TaskRun, context: RequestContext, updater: TaskUpdater) -> None:
        """One model turn. Only the message's text parts are given to the model."""
        requester, task_id = key
        text = "\n".join(get_text_parts(context.message.parts) if context.message else []).strip()
        if not text:
            await self._publish(updater, run.results)
            await self._finish(key, run, updater.reject, updater, TEXT_NO_TEXT)
            return
        runner = self._runner(requester)
        answer: list[str] = []
        session_id = _session_id(requester, context.context_id)
        try:
            session = await runner.session_service.get_session(
                app_name=APP_NAME, user_id=requester, session_id=session_id
            ) or await runner.session_service.create_session(
                app_name=APP_NAME, user_id=requester, session_id=session_id
            )
            with tools.task_context(task_id) as collected:
                run.results = collected
                message = types.Content(role="user", parts=[types.Part(text=text)])
                async for event in runner.run_async(user_id=requester, session_id=session.id, new_message=message):
                    if event.author != "user" and event.is_final_response() and event.content:
                        answer.extend(p.text for p in event.content.parts or [] if p.text and not p.thought)
        except Exception:
            logger.exception("retailer turn failed for task %s", task_id)
            if run.cancelling:
                await self._cancel_now(key, run, updater)
                return
            await self._publish(updater, run.results)
            await self._finish(key, run, updater.failed, updater, TEXT_TURN_FAILED)
            return
        if run.cancelling:
            await self._cancel_now(key, run, updater)
            return
        # The owner may already have decided while the turn ran; the same end-state rules as on resume apply.
        records = self._records(requester, task_id)
        self._owner_rejected(run.results, records)
        await self._publish(updater, run.results)
        states = [r["state"] for r in records]
        reply = "\n".join(answer).strip() or TEXT_NO_ANSWER
        if any(s in approvals.OPEN_STATES for s in states):
            # Approved counts as waiting too: an approval landing before the turn ends is
            # released by the next resume, never skipped.
            await updater.requires_input(self._say(updater, reply))
        elif states and all(s == "rejected" for s in states):
            await self._finish(key, run, updater.reject, updater, TEXT_REJECTED)
        else:
            await self._finish(key, run, updater.complete, updater, reply)

    async def _resume(self, key, run: _TaskRun, updater: TaskUpdater) -> None:
        """A follow-up to a task waiting for approval: release approved records, report rejected
        ones, decide the task state. No model runs and the message content is ignored."""
        requester, task_id = key
        results = run.results
        records = {r["approval_id"]: r for r in self._records(requester, task_id)}
        release_failed = False
        for i, item in enumerate(results):
            if item["request"] != policy.OWN_STORE or item["decision"] != "needs_approval":
                continue
            record = records.get(item["approval_id"])
            if record is None or record["state"] != "approved":
                continue
            try:
                released = await asyncio.to_thread(
                    tools.release_approved, requester, self._data_dir, record["approval_id"]
                )
            except Exception:
                logger.exception("release failed for approval %s", record["approval_id"])
                release_failed = True
                # The task ends failed; later approved records are not released into it.
                break
            if released is not None:
                results[i] = released
        current = self._records(requester, task_id)
        self._owner_rejected(results, current)
        states = [r["state"] for r in current]
        if run.cancelling and not release_failed:
            # A cancel waited for this release; the released rows go out in the cancelled
            # task's table (published by _cancel_now), never silently dropped.
            await self._cancel_now(key, run, updater)
            return
        await self._publish(updater, results)
        if release_failed:
            end, text = updater.failed, TEXT_RELEASE_FAILED
        elif any(s in approvals.OPEN_STATES for s in states):
            await updater.requires_input(self._say(updater, TEXT_WAITING))
            return
        elif "released" in states:
            end, text = updater.complete, TEXT_RELEASED
        elif states and all(s == "rejected" for s in states):
            end, text = updater.reject, TEXT_REJECTED
        elif "cancelled" in states:
            end, text = updater.cancel, TEXT_CANCELLED
        else:
            end, text = updater.failed, TEXT_LOST
        await self._finish(key, run, end, updater, text)

    async def cancel(self, context: RequestContext, event_queue) -> None:
        """Requester cancel. Waits for a running turn or release of the task, so
        every open record ends cancelled and released rows are published before the end."""
        requester = _requester_of(context.call_context)
        key = (requester, context.task_id)
        run = self._runs.setdefault(key, _TaskRun())
        run.cancelling = True
        async with run.lock:
            if run.finished:
                return
            await self._cancel_now(key, run, TaskUpdater(event_queue, context.task_id, context.context_id))


# --- card and app ---------------------------------------------------------------------------

SKILLS = [
    ("own_chain_weekly", "Own products, chain-wide weekly sales",
     "Weekly chain-wide sales of the requesting manufacturer's own products at this retailer."),
    ("own_segment_weekly", "Own products, weekly sales by store segment",
     "Weekly sales of the requester's own products per store segment; small cells are suppressed."),
    ("own_store_weekly", "Own products, store-level weekly sales",
     "Store-level weekly sales of the requester's own products; released only after the retailer approves "
     "each request, so the task waits for approval."),
    ("category_weekly", "Category totals and own share",
     "Weekly chain-wide totals of the requester's own categories and the requester's share; weeks dominated "
     "by one competitor are suppressed."),
]


def build_card(url: str) -> pb.AgentCard:
    """The public agent card: what can be asked and how to authenticate. No data values."""
    return pb.AgentCard(
        name="Retailer data agent",
        description=(
            "A grocery retailer's data agent for collaborative forecasting. Partner manufacturers ask in "
            "natural language; answers contain only results that pass the retailer's export policy, as a "
            "policy_results table next to the text."
        ),
        version="1.0.0",
        supported_interfaces=[
            pb.AgentInterface(url=url, protocol_binding=TransportProtocol.JSONRPC, protocol_version=PROTOCOL_VERSION_1_0)
        ],
        capabilities=pb.AgentCapabilities(streaming=False, push_notifications=False, extended_agent_card=False),
        security_schemes={
            "partnerToken": pb.SecurityScheme(
                http_auth_security_scheme=pb.HTTPAuthSecurityScheme(
                    scheme="Bearer", description="Partner token issued by the retailer to each manufacturer."
                )
            )
        },
        security_requirements=[pb.SecurityRequirement(schemes={"partnerToken": pb.StringList(list=[])})],
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain", "application/json"],
        skills=[
            pb.AgentSkill(id=sid, name=name, description=desc, tags=["cpfr", "sales"]) for sid, name, desc in SKILLS
        ],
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
    """The retailer A2A app. `tokens` is a {token: requester} dict or a token-file path
    (default <data_dir>/retailer/partners.json); none -> RuntimeError.

    Routes are mounted directly (no lifespan needed). Creating the app is a server start:
    approval records left pending/approved are marked abandoned (with audit lines).
    `app.state.request_handler.aclose()` drains running tasks on shutdown.
    """
    if not isinstance(tokens, dict):
        tokens = load_tokens(tokens if tokens is not None else tokens_path(data_dir))
    elif not tokens:
        raise RuntimeError("no partner tokens")
    approvals.abandon_open(data_dir)
    executor = RetailerExecutor(data_dir, as_of, model)
    card = build_card(f"http://{host}:{port}/")
    handler = DefaultRequestHandler(
        agent_executor=executor,
        task_store=InMemoryTaskStore(owner_resolver=_owner),
        agent_card=card,
    )
    routes = [
        *create_agent_card_routes(card),
        *create_jsonrpc_routes(handler, rpc_url="/", context_builder=_RequesterContextBuilder(), enable_v0_3_compat=False),
    ]
    app = Starlette(
        routes=routes,
        middleware=[Middleware(_BearerAuth, tokens=tokens, data_dir=data_dir, as_of=executor._as_of_text)],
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
    except (RuntimeError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    uvicorn.run(app, host=host, port=port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
