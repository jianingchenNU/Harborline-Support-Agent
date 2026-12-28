"""Node `sop_call_tool`: send the proposal of the last gather turn, or refuse it (M5.2).

Owner carry-over (changelog v1.1.15): "tool _meta only from agent/tools/mcp_caller.py and the
message being processed; the model proposes tool name + arguments only, against the SOP
allowlist and a step budget; tool results/retrieved text wrapped as untrusted". The proposal
goes through `McpToolCaller` (built here per call from `run_identity_from_state` and the run's
allowlist, `agent.sop.allowlist`): reserved key → unknown tool → not allowed → invalid arguments
are refused before any request (FR-SOP-02: a call outside the allowlist is `tool_not_allowed`:
event `sop.tool_not_allowed`, and ticket flag `tool_not_allowed` unless the tool is a known read
tool, M10.6: a refused read is only audited). "In M5a only read tools are
called; no write tool is ever called": the allowlist holds read tools only.

One call per superstep, recorded once (M5.1b: `node_effect`, seq = subtask ordinal * 1000 +
call index): a call replayed after a crash returns the recorded result and sends nothing again.
No row lock and no transaction is held while the tool runs; the effect (and the refusal's event
and flag) is written afterwards in one fenced transaction.

Results: a typed result is a fact (`policy.sops.registry.TOOL_FACTS`); ERP facts come only from
typed tool results. A tool error of type `Unavailable`, a transport failure, a missing transport
or no answer within `TOOL_TIMEOUT_S` (read at call time) is `Unavailable`: the run stops with
`erp_unavailable` (FR-TL-03, features/12), no retry loop. Any other typed error goes back to the
model. Then the step budget (FR-SOP-03): three turns in a row without new facts →
`step_budget_exceeded`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import GraphDeps, load_ticket, record_effect, run_context
from agent.drafting.derived import PLAIN_ID
from agent.runs.lease import TOOL_CALL_TIMEOUT_S
from agent.sop.allowlist import allowed_tools
from agent.sop.budget import Budget
from agent.sop.context import tool_result_block
from agent.sop.gather import RESULT
from agent.sop.state import SopState, seq_of
from agent.state import TicketState
from agent.tools.mcp_caller import (
    READ_ONLY_TOOLS,
    REFUSED_NOT_ALLOWED,
    McpToolCaller,
    ProposedToolCall,
    RunIdentity,
    ToolCallRefused,
    run_identity_from_state,
)
from common.errors import Unavailable
from common.logging import get_logger
from common.tickets.events import append_event
from policy.sops.registry import READ_TOOLS, TOOL_FACTS, default_sop_registry

NAME = "sop_call_tool"
# Seconds to wait for one tool result; read at call time (tests shorten it). The run lease
# outlasts it (agent.runs.lease, M5.1b).
TOOL_TIMEOUT_S: float = TOOL_CALL_TIMEOUT_S
ERP_UNAVAILABLE = "erp_unavailable"
STEP_BUDGET_EXCEEDED = "step_budget_exceeded"
TOOL_NOT_ALLOWED = "tool_not_allowed"  # refusal reason, ticket flag (FR-SOP-02)
EVENT_TOOL_NOT_ALLOWED = "sop.tool_not_allowed"
# A model-proposed call is model output (owner ruling 1, plan §4.1 "from M5 a proposed tool
# call"); the refusal itself is deterministic code.
ACTOR_TOOL_NOT_ALLOWED = "agent"
UNAVAILABLE = "Unavailable"
# Typed tool errors of contracts/mcp-tools.md; anything else is read as `Unavailable`.
ERROR_TYPES = frozenset(
    {"NotFound", "Conflict", "PolicyRejected", "Unauthorized", UNAVAILABLE, "ValidationError"}
)
OK, ERROR, REFUSED = "ok", "error", "refused"

_log = get_logger(__name__)


# M6.1: the code-only scope read after a model's `get_order` NotFound (CODE_ONLY_READ_TOOLS)
ORDER_TOOL = "get_order"
SCOPE_TOOL = "get_reference_scope"
CROSS_ACCOUNT_REFERENCE = "cross_account_reference"  # ticket flag, scope "other" only
EVENT_CROSS_ACCOUNT = "ticket.cross_account_reference"
ACTOR_SYSTEM = "system"


@dataclass(frozen=True)
class CallOutcome:
    outcome: str  # ok | error | refused
    error_type: str | None  # MCP error type (error) or refusal reason (refused)
    content: Any  # typed result (ok) or the error body (error); None when refused


async def _not_configured(name: str, arguments: dict[str, Any], *, meta: Any) -> Any:
    raise Unavailable("commerce-mcp is not configured for this worker")


def _mapping(value: object) -> dict[str, Any] | None:
    if isinstance(value, Mapping):
        return dict(cast(Mapping[str, Any], value))
    return None


def _read_result(result: object) -> CallOutcome:
    structured = _mapping(getattr(result, "structured_content", None))
    if getattr(result, "is_error", False) is True:
        body = _mapping((structured or {}).get("error")) or {}
        error_type = body.get("type")
        kind = (
            error_type if isinstance(error_type, str) and error_type in ERROR_TYPES else UNAVAILABLE
        )
        message = str(body.get("message", ""))[:500]
        return CallOutcome(ERROR, kind, {"error": {"type": kind, "message": message}})
    if structured is not None:
        return CallOutcome(OK, None, structured)
    parts = cast(list[object], getattr(result, "content", None) or [])
    texts = [text for part in parts if isinstance(text := getattr(part, "text", None), str)]
    return CallOutcome(OK, None, {"text": "\n".join(texts)})


async def execute(
    deps: GraphDeps, identity: RunIdentity, allowed: frozenset[str], pending: Mapping[str, Any]
) -> CallOutcome:
    """Send (or refuse) one proposed call. Never raises for a tool or transport failure."""
    caller = McpToolCaller(
        deps.mcp_call_tool or _not_configured,
        identity=identity,
        tool_schemas=deps.mcp_tool_schemas or {},
        allowed=allowed,
    )
    proposed = ProposedToolCall(name=str(pending["name"]), arguments=dict(pending["arguments"]))
    try:
        result = await asyncio.wait_for(caller.call(proposed), timeout=TOOL_TIMEOUT_S)
    except ToolCallRefused as refused:
        reason = TOOL_NOT_ALLOWED if refused.reason == REFUSED_NOT_ALLOWED else refused.reason
        return CallOutcome(REFUSED, reason, None)
    except Exception as err:  # timeout, Unavailable, transport or protocol failure
        _log.warning(
            "sop_tool_unavailable",
            tool=proposed.name,
            ticket_id=identity.ticket_id,
            error=type(err).__name__,
        )
        content = {"error": {"type": UNAVAILABLE, "message": "the tool did not answer"}}
        return CallOutcome(ERROR, UNAVAILABLE, content)
    return _read_result(result)


async def other_buyers_reference(
    deps: GraphDeps,
    state: SopState,
    name: str,
    pending: Mapping[str, Any],
    outcome: CallOutcome,
) -> bool:
    """True when the model's `get_order` answered NotFound and the code-only read
    `get_reference_scope` says the reference is ANOTHER buyer's order. Any failure of the read
    is False (no flag; the run goes on). The answer never reaches the model."""
    if name != ORDER_TOOL or outcome.outcome != ERROR or outcome.error_type != "NotFound":
        return False
    arguments: object = pending.get("arguments")
    ref = cast(Mapping[str, Any], arguments).get("ref") if isinstance(arguments, Mapping) else None
    if not isinstance(ref, str) or not ref.strip():
        return False
    from agent.sop.code_reads import CodeReadFailed, read_tool  # import cycle: code_reads uses us

    try:
        content = await read_tool(deps, state, SCOPE_TOOL, {"reference": ref})
    except CodeReadFailed:
        return False
    scope = cast(Mapping[str, Any], content).get("scope") if isinstance(content, Mapping) else None
    return scope == "other"


def order_reference(name: str, pending: Mapping[str, Any]) -> str | None:
    """M6.5b: the reference a `get_order` call asked for, when it is a plain id (the drafter's
    not-found statement names it as the buyer wrote it); None otherwise."""
    if name != "get_order":
        return None
    arguments: object = pending.get("arguments")
    if not isinstance(arguments, Mapping):
        return None
    ref: object = cast(Mapping[str, Any], arguments).get("ref")
    if isinstance(ref, str) and PLAIN_ID.fullmatch(ref):
        return ref
    return None


def digest(content: Any) -> str:
    text = json.dumps(content, sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def _model_text(outcome: CallOutcome) -> str:
    if outcome.outcome == REFUSED:
        return (
            f"refused: {outcome.error_type}. Nothing was sent. Use only the tools you are "
            "given, with their own arguments."
        )
    return tool_result_block(outcome.content)


async def sop_call_tool(state: SopState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    spec = default_sop_registry().get(state["sop_id"])
    calls = list(state.get("calls") or [])
    seq = seq_of(state, len(calls))
    pending: Mapping[str, Any] = state.get("pending") or {}
    identity = run_identity_from_state(state)
    allowed = allowed_tools(spec, sender_verified=identity.sender_verified)

    outcome = await execute(ctx.deps, identity, allowed, pending)  # no transaction is open

    name = str(pending.get("name"))
    # M6.1 (features/08 cross-account reference, pinned mechanism): after the model's
    # `get_order` answered NotFound, CODE reads the reference's scope; the model's transcript
    # keeps the plain NotFound and never sees the scope
    cross_account = await other_buyers_reference(ctx.deps, state, name, pending, outcome)
    digests = list(state.get("digests") or [])
    facts = dict(state.get("facts") or {})
    new_facts = False
    if outcome.outcome == OK:
        key = digest(outcome.content)
        new_facts = key not in digests
        if new_facts:
            digests.append(key)
        fact = TOOL_FACTS.get(name)
        if fact is not None:
            facts[fact] = outcome.content
    budget = Budget.from_dict(state["budget"]).record(call_made=True, new_facts=new_facts)
    not_allowed = outcome.outcome == REFUSED and outcome.error_type == TOOL_NOT_ALLOWED
    # M10.6: the ticket's warning; any name that is not a known read tool counts as a write
    warns = not_allowed and name not in READ_ONLY_TOOLS | READ_TOOLS
    call_id = str(pending.get("id"))
    record: dict[str, Any] = {
        "call_id": call_id,
        "name": name,
        "tool": name,
        "outcome": outcome.outcome,
        "error_type": outcome.error_type,
        # M6.1: the typed result of an OK call (the drafter's `[tool:<id>]` block)
        "result": outcome.content if outcome.outcome == OK else None,
    }
    reference = order_reference(name, pending)
    if reference is not None:  # M6.5b: the drafter's not-found statement names it
        record["reference"] = reference
    update: dict[str, Any] = {
        "path": [*(state.get("path") or []), NAME],
        "calls": [*calls, record],
        "transcript": [
            *(state.get("transcript") or []),
            {"kind": RESULT, "id": call_id, "content": _model_text(outcome)},
        ],
        "pending": None,
        "digests": digests,
        "facts": facts,
        "budget": budget.as_dict(),
        "tool_not_allowed": bool(state.get("tool_not_allowed")) or warns,
    }
    if outcome.error_type == UNAVAILABLE:
        update["review_reason"] = ERP_UNAVAILABLE
    elif budget.idle_exceeded():
        update["review_reason"] = STEP_BUDGET_EXCEEDED
    _log.info(
        "sop_tool_call",
        ticket_id=state["ticket_id"],
        sop_id=spec.sop_id,
        tool=name if name in (ctx.deps.mcp_tool_schemas or {}) else None,
        outcome=outcome.outcome,
        error_type=outcome.error_type,
    )

    async def write(session: AsyncSession) -> dict[str, Any]:
        if cross_account:
            ticket = await load_ticket(session, cast(TicketState, state))
            if CROSS_ACCOUNT_REFERENCE not in ticket.flags:
                ticket.flags = [*ticket.flags, CROSS_ACCOUNT_REFERENCE]
            await append_event(
                session,
                ticket_id=ticket.id,
                type=EVENT_CROSS_ACCOUNT,
                actor=ACTOR_SYSTEM,
                payload={"message_id": state["message_id"], "sop_id": spec.sop_id},
            )
        if not_allowed:
            ticket = await load_ticket(session, cast(TicketState, state))
            if warns and TOOL_NOT_ALLOWED not in ticket.flags:
                ticket.flags = [*ticket.flags, TOOL_NOT_ALLOWED]
            await append_event(
                session,
                ticket_id=ticket.id,
                type=EVENT_TOOL_NOT_ALLOWED,
                actor=ACTOR_TOOL_NOT_ALLOWED,
                payload={"message_id": state["message_id"], "sop_id": spec.sop_id, "tool": name},
            )
        return update

    return await record_effect(ctx, NAME, write, seq=seq)


__all__ = [
    "CROSS_ACCOUNT_REFERENCE",
    "ERP_UNAVAILABLE",
    "EVENT_CROSS_ACCOUNT",
    "EVENT_TOOL_NOT_ALLOWED",
    "NAME",
    "STEP_BUDGET_EXCEEDED",
    "TOOL_NOT_ALLOWED",
    "TOOL_TIMEOUT_S",
    "CallOutcome",
    "execute",
    "sop_call_tool",
]
