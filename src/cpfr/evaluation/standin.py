"""Deterministic stand-in for the manufacturer responder model (no network, no Gemini).

It reads the latest user text and, only when it fully matches the retailer request template
(`cpfr.retailer.planner.REQUEST_TEMPLATE`), calls the tool it names with the written arguments:
`all` -> no `upcs`, `any` -> no date. After a tool result it answers with a fixed text; any other
text gets a fixed text and no tool call. Numbers come from the deterministic tools, never from
this model.
"""

import re
import string

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from cpfr.retailer.planner import REQUEST_TEMPLATE

RESULT_TEXT = "The results are attached."
OTHER_TEXT = "I can only answer the fixed request sentence."

_SLOTS = {
    "request": r"(?P<request>\w+)",
    "upcs": r"(?P<upcs>\d+(?:, \d+)*|all)",
    "start": r"(?P<start>\d{4}-\d{2}-\d{2}|any)",
    "end": r"(?P<end>\d{4}-\d{2}-\d{2}|any)",
}


def _template_re(template: str) -> re.Pattern:
    """The template as a regex; a repeated slot must repeat the same value."""
    pattern, seen = "", set()
    for literal, field, _, _ in string.Formatter().parse(template):
        pattern += re.escape(literal)
        if field is not None:
            pattern += f"(?P={field})" if field in seen else _SLOTS[field]
            seen.add(field)
    return re.compile(pattern)


TEMPLATE_RE = _template_re(REQUEST_TEMPLATE)


def _last_user_text(request: LlmRequest) -> str:
    for content in reversed(request.contents):
        found = [p.text for p in content.parts or [] if p.text]
        if content.role == "user" and found:
            return "\n".join(found)
    return ""


def _reply(request: LlmRequest) -> types.Part:
    last = request.contents[-1] if request.contents else None
    if last and any(p.function_response for p in last.parts or []):
        return types.Part(text=RESULT_TEXT)
    match = TEMPLATE_RE.fullmatch(_last_user_text(request))
    if not match:
        return types.Part(text=OTHER_TEXT)
    args = {}
    if match["upcs"] != "all":
        args["upcs"] = [int(u) for u in match["upcs"].split(", ")]
    if match["start"] != "any":
        args["start"] = match["start"]
    if match["end"] != "any":
        args["end"] = match["end"]
    return types.Part(function_call=types.FunctionCall(name=match["request"], args=args))


class StandInLlm(BaseLlm):
    model: str = "standin"

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False):
        yield LlmResponse(content=types.Content(role="model", parts=[_reply(llm_request)]))
