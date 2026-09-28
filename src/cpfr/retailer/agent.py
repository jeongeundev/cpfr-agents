"""The retailer's data agent: a Gemini LLM that answers a manufacturer only through policy-gated tools.

The requester, as-of week and data dir are fixed when the agent is built; the LLM never sees
them as tool arguments. The instruction carries no data values -- it is guidance, not a control.
"""

import datetime as dt
import os
from pathlib import Path

from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm

from cpfr.retailer.tools import build_tools

DEFAULT_MODEL = "gemini-2.5-flash"

INSTRUCTION = """\
You are the data agent of a grocery retailer, answering questions from the manufacturer {requester}
in a CPFR (collaborative forecasting) setting.

- Answer only with numbers returned by your tools. Never guess or invent values.
- Use list_own_products to map product names to UPCs. Only the requester's own products exist for you.
- Chain-wide weekly sales: own_chain_weekly. By store segment: own_segment_weekly.
  Store-level: own_store_weekly. Category totals and the requester's share: category_weekly.
- Dates are YYYY-MM-DD week-ending dates. When a request gives upcs all, category all, start any or
  end any, omit that argument (all own products or categories, no date limit).
- Every tool result has a decision. If it is "deny", tell the requester the request was refused and
  give the reason. If it is "needs_approval", tell them the request is waiting for the retailer's
  approval and no data was released. Report suppressed_cells / suppressed_weeks when they are non-zero.
- There is no tool for competitors' individual products or brands, other categories, or the store
  list. Decline such requests.
"""


def build_agent(
    requester: str,
    data_dir: Path | str = "data",
    as_of: dt.date | str | None = None,
    model: str | BaseLlm = DEFAULT_MODEL,
) -> LlmAgent:
    """An agent serving `requester`, reading `data_dir`/retailer only, seeing weeks up to `as_of`.

    `model` is a model name or a BaseLlm instance (e.g. a scripted model in tests). The A2A
    server reuses this agent as is; per-task approval wiring comes from `tools.task_context`.
    """
    return LlmAgent(
        name="retailer_agent",
        model=model,
        description="Retailer data agent that releases only export-policy-approved results.",
        instruction=INSTRUCTION.format(requester=requester),
        tools=build_tools(requester, data_dir, as_of),
    )


def agent_from_env() -> LlmAgent:
    """Build from CPFR_REQUESTER (required), CPFR_AS_OF, CPFR_DATA_DIR, CPFR_MODEL."""
    requester = os.environ.get("CPFR_REQUESTER")
    if not requester:
        raise RuntimeError("CPFR_REQUESTER must be set (e.g. CPFR_REQUESTER=KELLOGG)")
    return build_agent(
        requester,
        data_dir=os.environ.get("CPFR_DATA_DIR", "data"),
        as_of=os.environ.get("CPFR_AS_OF") or None,
        model=os.environ.get("CPFR_MODEL", DEFAULT_MODEL),
    )
