"""Scripted ADK model for key-less tests (no network, no Gemini).

`ScriptedLlm` is a BaseLlm whose replies come from a script instead of a model. Each call
to the model records the request it received (`requests`) so tests can assert exactly what
reached the model, then answers with the next script step. A step is:
- a str: a text reply;
- a `types.Part` (see `call`) or a list of Parts: e.g. one or more function calls;
- a callable taking the LlmRequest and returning one of the above (reactive steps); an async
  callable is awaited, so a step can wait on an event to hold the model mid-turn.
When the script is empty, `respond(llm_request)` is used if set, else a fixed text.

Typical tool round trip: script [call("own_chain_weekly", upcs=[1001]), "done"] makes the
model call the tool once, then answer "done" after seeing the tool result.
"""

import inspect
from collections.abc import Callable
from typing import Any

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import Field

DEFAULT_TEXT = "No further script."


def call(name: str, **args: Any) -> types.Part:
    """A function-call part, as the model would emit it."""
    return types.Part(function_call=types.FunctionCall(name=name, args=args))


def texts(request: LlmRequest) -> list[str]:
    """Every text in the request contents, in order."""
    return [p.text for c in request.contents for p in c.parts or [] if p.text]


def parts(request: LlmRequest) -> list[types.Part]:
    """Every content part in the request, in order."""
    return [p for c in request.contents for p in c.parts or []]


def last_user_text(request: LlmRequest) -> str:
    """Text of the latest user content that carries text ('' if none)."""
    for content in reversed(request.contents):
        found = [p.text for p in content.parts or [] if p.text]
        if content.role == "user" and found:
            return "\n".join(found)
    return ""


def has_tool_result(request: LlmRequest) -> bool:
    """True when the latest content is a tool result (the model is answering after a call)."""
    last = request.contents[-1] if request.contents else None
    return bool(last and any(p.function_response for p in last.parts or []))


class ScriptedLlm(BaseLlm):
    model: str = "scripted"
    script: list[Any] = Field(default_factory=list)
    respond: Callable[[LlmRequest], Any] | None = None
    requests: list[LlmRequest] = Field(default_factory=list)

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False):
        self.requests.append(llm_request.model_copy(deep=True))
        if self.script:
            step = self.script.pop(0)
        elif self.respond is not None:
            step = self.respond
        else:
            step = DEFAULT_TEXT
        if callable(step):
            step = step(llm_request)
        if inspect.isawaitable(step):
            step = await step
        if isinstance(step, str):
            step = [types.Part(text=step)]
        elif isinstance(step, types.Part):
            step = [step]
        yield LlmResponse(content=types.Content(role="model", parts=list(step)))
