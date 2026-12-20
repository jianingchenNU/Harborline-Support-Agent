"""Nodes `sop_start`, `sop_extract`, `sop_decide` and `sop_propose` of the SOP subgraph
(plan §4.3; M5.2). `sop_gather` and `sop_call_tool` have their own modules.

- `sop_start` writes `sop.started` {message_id, sop_id, sop_version, subtask} (actor `system`:
  the registry lookup is deterministic code, owner ruling 1) once per subtask, through
  `node_effect`. It stops the SOP at once, deterministically and before any model is asked:
  - `unverified_sender`: the sender is not verified and the SOP requires a fact only a tool
    yields (account data an unverified sender never gets, constitution IX). Owner ruling
    2026-12-19: "unverified sender gets its own reason and flag" (the ticket flag and event are
    written by `human_review`, for a message that may change the ticket). It comes before every
    other reason of the SOP (`unsupported_change`, `needs_info`). An SOP that requires no tool
    fact (SOP-GEN-01, SOP-KB-02, ...) runs as before for an unverified sender;
  - `buyer_message_needs_reply`: SOP-NOI-01 (the classifier said `auto_reply_or_noise`) for a
    verified sender. M5.2 owner note: "a message from a verified contact of the ticket's buyer
    is never closed without a reply or a human, even when the classifier says
    `auto_reply_or_noise`; silent closing stays header-based". A verified sender in an SOP run
    is a contact of the ticket's buyer: a verified contact of another buyer is sent to a human
    by `identify_sender` and never classified;
  - `erp_unavailable`: the SOP needs a tool in a worker that has no commerce-mcp transport or
    no tool schemas.
- `sop_extract` asks the "fast" model (changelog v1.1.15; thinking off) for what the BUYER
  states, only for the SOP's required facts that no tool yields (`BUYER_FACTS`) and that are
  still missing; nothing else of its answer is kept, so an ERP fact never comes from a model
  ("ERP facts only from typed tool results"). Without such a fact no model is called, nor
  when the message is not from a verified contact of the ticket's buyer (its text is kept out
  of model context, `agent.sop.context.buyer_email`).
- `sop_decide` (pure): a `change_kind` of `ship_to` stated by the buyer → `unsupported_change`
  and nothing is proposed (M5.2 owner note: "a request to change the delivery address is
  handed to a human until the tool supports it"); required facts missing → `needs_info` (with
  `ask_for`); `policy_id:
  none` → no verdict (the risk gate blocks any write of such an SOP); otherwise the policy
  engine decides on typed facts (constitution II). M5.2 part 1 derives no policy facts from the
  tool results yet, so an SOP with a policy stops with `needs_info` naming the policy's inputs.
- `sop_propose` (pure): typed `ProposedAction`s from the verdict, never free text. M5.2 part 1
  proposes none (M5a calls no write tool; the proposals come with the policy facts).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast
from uuid import UUID

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from agent.deps import record_effect, record_update, run_context
from agent.prompt_files import load_prompt
from agent.sop.allowlist import allowed_tools
from agent.sop.context import buyer_email
from agent.sop.state import SopState, seq_of
from agent.tools.mcp_caller import run_identity_from_state
from common.logging import get_logger
from common.tickets.events import append_event
from policy import PolicyVerdict, default_registry
from policy.facts import FACTS_BY_POLICY
from policy.sops.registry import (
    BUYER_FACTS,
    NO_POLICY,
    TOOL_FACTS,
    SopSpec,
    default_sop_registry,
)

START, EXTRACT, DECIDE, PROPOSE = "sop_start", "sop_extract", "sop_decide", "sop_propose"
EVENT_STARTED = "sop.started"
ACTOR_STARTED = "system"
EXTRACT_PROMPT = "sop_extract"
EXTRACT_ROLE = "fast"
ERP_UNAVAILABLE = "erp_unavailable"
MODEL_UNAVAILABLE = "model_unavailable"
NEEDS_INFO = "needs_info"
UNVERIFIED_SENDER = "unverified_sender"
BUYER_MESSAGE_NEEDS_REPLY = "buyer_message_needs_reply"
UNSUPPORTED_CHANGE = "unsupported_change"
NOISE_SOP = "SOP-NOI-01"  # intent `auto_reply_or_noise` (intent_map.yaml)
CHANGE_KIND = "change_kind"  # a buyer fact (BUYER_FACTS)
UNSUPPORTED_CHANGE_KINDS: frozenset[str] = frozenset({"ship_to"})  # commerce-mcp refuses them
_TOOL_FACT_NAMES: frozenset[str] = frozenset(TOOL_FACTS.values())
MAX_STATEMENT_CHARS = 500

_log = get_logger(__name__)


def _path(state: SopState, name: str) -> list[str]:
    return [*(state.get("path") or []), name]


def _spec(state: SopState) -> SopSpec:
    return default_sop_registry().get(state["sop_id"])


# --- sop_start --------------------------------------------------------------------------------
def needs_account_data(spec: SopSpec) -> bool:
    """The SOP requires a fact that only a (account) read tool yields."""
    return any(fact in _TOOL_FACT_NAMES for fact in spec.required_facts)


def start_reason(spec: SopSpec, *, sender_verified: bool, no_transport: bool) -> str | None:
    """The reason that stops the SOP before any model turn, or None (see the module doc)."""
    if not sender_verified and needs_account_data(spec):
        return UNVERIFIED_SENDER
    if sender_verified and spec.sop_id == NOISE_SOP:
        return BUYER_MESSAGE_NEEDS_REPLY
    if no_transport and allowed_tools(spec, sender_verified=sender_verified):
        return ERP_UNAVAILABLE
    return None


async def sop_start(state: SopState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    spec = _spec(state)
    identity = run_identity_from_state(state)
    no_transport = ctx.deps.mcp_call_tool is None or ctx.deps.mcp_tool_schemas is None
    update: dict[str, Any] = {"path": _path(state, START)}
    reason = start_reason(spec, sender_verified=identity.sender_verified, no_transport=no_transport)
    if reason is not None:
        update["review_reason"] = reason

    async def write(session: AsyncSession) -> dict[str, Any]:
        await append_event(
            session,
            ticket_id=UUID(state["ticket_id"]),
            type=EVENT_STARTED,
            actor=ACTOR_STARTED,
            payload={
                "message_id": state["message_id"],
                "sop_id": spec.sop_id,
                "sop_version": spec.version,
                "subtask": int(state.get("ordinal", 0)),
            },
        )
        return update

    _log.info(
        "sop_started",
        ticket_id=state["ticket_id"],
        sop_id=spec.sop_id,
        sop_version=spec.version,
        review_reason=reason,
    )
    return await record_effect(ctx, START, write, seq=seq_of(state))


# --- sop_extract ------------------------------------------------------------------------------
class SopExtraction(BaseModel):
    """What the extraction model may answer: fact name -> statement of the buyer."""

    model_config = ConfigDict(extra="forbid")

    facts: dict[str, object]


def buyer_facts_needed(spec: SopSpec, facts: Mapping[str, Any]) -> list[str]:
    return [f for f in spec.required_facts if f in BUYER_FACTS and f not in facts]


def keep_statements(answer: Mapping[str, object], wanted: list[str]) -> dict[str, str]:
    """Only the wanted buyer facts, only non-empty text, cut to `MAX_STATEMENT_CHARS`."""
    kept: dict[str, str] = {}
    for name in wanted:
        value = answer.get(name)
        if isinstance(value, str) and value.strip():
            kept[name] = value.strip()[:MAX_STATEMENT_CHARS]
    return kept


async def sop_extract(state: SopState, config: RunnableConfig) -> dict[str, Any]:
    spec = _spec(state)
    facts = dict(state.get("facts") or {})
    wanted = buyer_facts_needed(spec, facts)
    if not wanted:  # nothing the buyer must state: no model call, nothing to record
        return {"path": _path(state, EXTRACT)}
    ctx = run_context(config)
    email = await buyer_email(ctx, state)  # short read, closed before the model call
    if email is None:  # not the buyer's message: no model reads it (M5 owner note)
        return {"path": _path(state, EXTRACT)}
    prompt = load_prompt(EXTRACT_PROMPT)
    system = f"{prompt.text}\n\nFacts to fill: {', '.join(wanted)}"
    try:
        model = ctx.deps.models.get(EXTRACT_ROLE)
        structured = model.with_structured_output(SopExtraction)
        answer = await structured.ainvoke(
            [SystemMessage(content=system), HumanMessage(content=email)]
        )
        parsed = SopExtraction.model_validate(answer)
    except Exception as err:
        _log.warning("sop_extract_failed", ticket_id=state["ticket_id"], error=type(err).__name__)
        update = {"path": _path(state, EXTRACT), "review_reason": MODEL_UNAVAILABLE}
        return await record_update(ctx, EXTRACT, update, seq=seq_of(state))
    facts.update(keep_statements(parsed.facts, wanted))
    return await record_update(
        ctx, EXTRACT, {"path": _path(state, EXTRACT), "facts": facts}, seq=seq_of(state)
    )


# --- sop_decide -------------------------------------------------------------------------------
def missing_facts(spec: SopSpec, facts: Mapping[str, Any]) -> list[str]:
    return [f for f in spec.required_facts if f not in facts]


def policy_facts(policy_id: str, facts: Mapping[str, Any]) -> BaseModel | None:
    """The policy's typed facts from the gathered facts, or None when they cannot be built.

    The facts of a policy (`policy.facts`) are named fields; the gathered facts are named after
    the tool results (`order`, `shipment`, ...). M5.2 part 1 maps nothing onto them, so this
    is None for every shipped policy until the derivations are added."""
    model = FACTS_BY_POLICY.get(policy_id)
    if model is None:
        return None
    try:
        return model.model_validate({k: v for k, v in facts.items() if k in model.model_fields})
    except ValidationError:
        return None


def change_kind_of(facts: Mapping[str, Any]) -> str | None:
    """The buyer's `change_kind` as a token (`Ship to` → `ship_to`), None when not stated."""
    value = facts.get(CHANGE_KIND)
    if not isinstance(value, str) or not value.strip():
        return None
    return "_".join(value.strip().lower().replace("-", " ").split())


async def sop_decide(state: SopState, config: RunnableConfig) -> dict[str, Any]:
    spec = _spec(state)
    facts = dict(state.get("facts") or {})
    update: dict[str, Any] = {"path": _path(state, DECIDE), "verdict": None, "ask_for": []}
    if change_kind_of(facts) in UNSUPPORTED_CHANGE_KINDS:
        update["review_reason"] = UNSUPPORTED_CHANGE
        return update
    missing = missing_facts(spec, facts)
    if missing:
        update.update(review_reason=NEEDS_INFO, ask_for=missing)
        return update
    if spec.policy_id == NO_POLICY:
        return update
    typed = policy_facts(spec.policy_id, facts)
    if typed is None:
        model = FACTS_BY_POLICY.get(spec.policy_id)
        inputs = sorted(model.model_fields) if model is not None else [spec.policy_id]
        update.update(review_reason=NEEDS_INFO, ask_for=[f"policy:{name}" for name in inputs])
        return update
    verdict: PolicyVerdict = default_registry().evaluate(spec.policy_id, typed)
    update["verdict"] = verdict.model_dump(mode="json")
    if verdict.decision == NEEDS_INFO:
        update.update(review_reason=NEEDS_INFO, ask_for=list(verdict.ask_for))
    return update


# --- sop_propose ------------------------------------------------------------------------------
async def sop_propose(state: SopState, config: RunnableConfig) -> dict[str, Any]:
    proposed = cast(list[dict[str, Any]], [])  # M5.2 part 1: no ProposedAction is built
    return {"path": _path(state, PROPOSE), "proposed_actions": proposed}


__all__ = [
    "BUYER_MESSAGE_NEEDS_REPLY",
    "DECIDE",
    "EVENT_STARTED",
    "EXTRACT",
    "NEEDS_INFO",
    "PROPOSE",
    "START",
    "UNSUPPORTED_CHANGE",
    "UNVERIFIED_SENDER",
    "SopExtraction",
    "buyer_facts_needed",
    "change_kind_of",
    "keep_statements",
    "missing_facts",
    "needs_account_data",
    "policy_facts",
    "sop_decide",
    "sop_extract",
    "sop_propose",
    "sop_start",
    "start_reason",
]
