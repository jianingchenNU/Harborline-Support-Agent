"""Node `run_sop` (plan §4.1, §4.3; M5.2): run the SOP subgraph for one planned subtask.

The ticket graph runs this node once per subtask, in `plan_subtasks` order (highest risk
first): ordinal = number of SOP results already in the state. The subgraph (`agent.sop.graph`)
gets the run's ids and the sender of THIS message (the identity of every tool call,
`agent.tools.mcp_caller`); nothing else of the ticket state. Its outcome becomes one entry of
`sop_results` ({sop_id, sop_version, intent, ordinal, path, calls, facts, verdict, ask_for,
review_reason}), its proposals are appended to `proposed_actions`, a review reason ends the
loop, except `needs_info` while subtasks are left (→ `human_review`; M6.2a:
`sanctions_hit`, the order's destination screened out by
`sop_decide`, → `escalate` with that screen as `sanctions_screen` and the run flag), and a
refused out-of-allowlist call of a write tool adds the per-run flag `tool_not_allowed` (the
ticket flag and the event were written by `sop_call_tool`).

Owner rules quoted (changelog v1.1.15, M5.1b): "In M5a only read tools are called; no write
tool is ever called." Every node writes through `node_effect` (fenced, once); no row lock or
open transaction across a model or tool call; one tool call per superstep (checkpointed, never
repeated). This node's own effect (seq = ordinal) holds its update only; a replayed node
returns it without running the subgraph again.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import patch_config
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import record_effect, run_context
from agent.sop.budget import Budget
from agent.sop.call_tool import TOOL_NOT_ALLOWED
from agent.sop.graph import RECURSION_LIMIT, build_sop_graph
from agent.sop.steps import record_repeats, without_repeats
from agent.state import TicketState
from policy.sops.registry import default_sop_registry

NAME = "run_sop"
SANCTIONS_HIT = "sanctions_hit"  # M6.2a: an SOP run whose order's destination is screened out


def ordinal_of(state: TicketState) -> int:
    """Index of the next subtask to run (= SOP results so far)."""
    return len(state.get("sop_results") or [])


def has_next_subtask(state: TicketState) -> bool:
    return ordinal_of(state) < len(state.get("subtasks") or [])


async def run_sop(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    ordinal = ordinal_of(state)
    subtask = (state.get("subtasks") or [])[ordinal]
    spec = default_sop_registry().get(str(subtask["sop_id"]))
    sop_input: dict[str, Any] = {
        "ticket_id": state["ticket_id"],
        "message_id": state["message_id"],
        "sender": state.get("sender"),
        "ordinal": ordinal,
        "intent": str(subtask["intent"]),
        "sop_id": spec.sop_id,
        "sop_version": spec.version,
        "path": [],
        "transcript": [],
        "pending": None,
        "turns": 0,
        "calls": [],
        "digests": [],
        "facts": {},
        "budget": Budget.new(spec).as_dict(),
        "tool_not_allowed": False,
        "review_reason": None,
        "verdict": None,
        "policy_facts": None,
        "ask_for": [],
        "proposed_actions": [],
    }
    final: dict[str, Any] = await build_sop_graph().ainvoke(
        sop_input, patch_config(config, recursion_limit=RECURSION_LIMIT)
    )
    reason = final.get("review_reason")
    result = {
        "sop_id": spec.sop_id,
        "sop_version": spec.version,
        "intent": str(subtask["intent"]),
        "ordinal": ordinal,
        "path": list(final.get("path") or []),
        "calls": list(final.get("calls") or []),
        "facts": dict(final.get("facts") or {}),
        "verdict": final.get("verdict"),
        "policy_facts": final.get("policy_facts"),
        "ask_for": list(final.get("ask_for") or []),
        "review_reason": reason,
    }
    for key in ("order_ambiguous", "order_withheld"):  # M6.5b: no order data to the drafter
        if final.get(key):
            result[key] = True
    actions: list[dict[str, Any]] = [
        *(state.get("proposed_actions") or []),
        *(final.get("proposed_actions") or []),
    ]
    kept = without_repeats(actions)
    update: dict[str, Any] = {
        "path": [NAME],
        "sop_results": [*(state.get("sop_results") or []), result],
        "proposed_actions": kept,
    }
    if reason:
        update["review_reason"] = reason
    flags: list[str] = []
    if final.get("tool_not_allowed") and TOOL_NOT_ALLOWED not in (state.get("flags") or []):
        flags.append(TOOL_NOT_ALLOWED)
    screen = final.get("destination_screen")
    if reason == SANCTIONS_HIT and screen:
        # M6.2a: the order's destination screen replaces the text screen for `escalate`
        update["sanctions_screen"] = screen
        if SANCTIONS_HIT not in (state.get("flags") or []):
            flags.append(SANCTIONS_HIT)
    if flags:
        update["flags"] = flags

    async def write(session: AsyncSession) -> dict[str, Any]:
        await record_repeats(session, state, actions, kept)
        return update

    return await record_effect(ctx, NAME, write, seq=ordinal)


__all__ = ["NAME", "has_next_subtask", "ordinal_of", "run_sop"]
