"""Node `risk_gate` (plan §4.1, §4.4; M5.2): every proposed action through `agent.risk.gate`.

Constitution I: the gate is code; it reads the SOP's policy verdict (constitution II), the
SOP's default autonomy, the run's flags and the sender's verification, never model output.
M5a executes nothing ("In M5a only read tools are called; no write tool is ever called"), so
`auto` and `approval` both go to a human. The review reason is the most severe outcome:
any `escalate` → `escalation_required`; else any `block` → `action_blocked`; else any `auto` or
`approval` → `action_proposed`; nothing proposed → no reason (the run goes on to
`update_ticket`).

A recorded effect (gate fix 1, F2; constitution V: "Every action and decision is appended to
ticket_events"): one event `risk_gate.decided` (actor `system`: the gate is code) per proposed
action, {message_id, action_type, entity_id, idempotency_key, outcome, approvers (sorted),
reasons, review_reason (the reason this action alone gives)}, written with the node's effect in
one fenced transaction, so a replayed node writes nothing twice. No text of the email or of the
payload is written.

Graph 1.2 (M5.4c, m5b-plan §4.2): the routing rules, in order: any `escalate` or the run flag
`sanctions_hit` → `escalation_required` (node `escalate`); an SOP review reason or any `block` →
`human_review` with the most severe reason (decision 40, D4); a ticket that is not
agent-actionable → `agent_not_actionable`; a pending request of another message for the same
(action_type, entity) → `approval_pending`; nothing proposed → `update_ticket`; every action
`auto` and tier R1 → `execute_actions`; otherwise → `request_approval`. The gate outcomes are kept
in `gate_decisions` for the router. The effect seq is the approval round (round 0 = the M5a seq
0). A run that started under graph 1.0/1.1 keeps the M5a rule above (`is_legacy`, S2).

A proposed action (contracts/agent-state.md `ProposedAction`, as JSON) is gated with the
verdict of the SOP that proposed it (`sop_ordinal`, index into `sop_results`); one that cannot
be read is blocked (fail closed).

Amount validator (M6.2a, features/08 "Amounts in tool calls must come from the policy
verdict"): a money action (`issue_credit_note`, `issue_refund`) that the gate would let through
(`auto` or `approval`) on a band verdict (`auto_approve`, `needs_approval`) must carry exactly the
verdict's `computed.eligible_amount` (minor units and currency; the action's
`payload.amount`, else its `amount`). A different, missing or zero-for-nonzero amount, or a
verdict without an eligible amount, is blocked with reason `amount_mismatch_with_verdict`
(fail closed). The earlier rules (unverified sender, sanctions, R4, reject, needs_info,
escalate) decide first: they never reach this check.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, cast, get_args
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from agent.approvals import entity_of, pending_entities
from agent.deps import record_effect, run_context
from agent.risk import Autonomy, GateAction, GateDecision, gate
from agent.sop.facts import documents_issued
from agent.state import TicketState
from agent.tools.mcp_caller import run_identity_from_state
from common.logging import get_logger
from common.money import Money
from common.tickets.actionable import agent_actionable
from common.tickets.events import append_event
from common.tickets.models import Ticket
from policy import PolicyVerdict
from policy.sops.registry import default_sop_registry

NAME = "risk_gate"
EVENT_DECIDED = "risk_gate.decided"
ACTOR = "system"
ACTION_PROPOSED = "action_proposed"
ESCALATION_REQUIRED = "escalation_required"
NEEDS_INFO = "needs_info"  # of an SOP run; it stays in `sop_results`
ACTION_BLOCKED = "action_blocked"
AGENT_NOT_ACTIONABLE = "agent_not_actionable"  # m5b-plan §4.2 rule 3
APPROVAL_PENDING = "approval_pending"  # rule 4: no second approval for the same entity
SANCTIONS_HIT = "sanctions_hit"
AMOUNT_MISMATCH = "amount_mismatch_with_verdict"
MONEY_ACTIONS: frozenset[str] = frozenset({"issue_credit_note", "issue_refund"})
BAND_VERDICTS: frozenset[str] = frozenset({"auto_approve", "needs_approval"})
AMOUNT_BLOCK = GateDecision(outcome="block", approvers=frozenset(), reasons=(AMOUNT_MISMATCH,))
APPROVAL_GRAPH = (1, 2)  # the first graph version with the approval nodes (M5.4c)
UNREADABLE = GateDecision(outcome="block", approvers=frozenset(), reasons=("unreadable_action",))

_log = get_logger(__name__)


def review_reason(decisions: Iterable[GateDecision]) -> str | None:
    outcomes = {d.outcome for d in decisions}
    if "escalate" in outcomes:
        return ESCALATION_REQUIRED
    if "block" in outcomes:
        return ACTION_BLOCKED
    if outcomes & {"auto", "approval"}:
        return ACTION_PROPOSED
    return None


def run_flags(state: TicketState) -> frozenset[str]:
    flags = set(state.get("flags") or [])
    classification = state.get("classification") or {}
    if classification.get("injection_suspected") is True:
        flags.add("injection_suspected")
    return frozenset(flags)


AutonomyFor = Callable[[str], Autonomy]
LEVELS: frozenset[str] = frozenset(get_args(Autonomy))
FAIL_CLOSED_AUTONOMY: Autonomy = "L0"  # the level at which the gate never answers `auto`


def autonomy_of(sop: Mapping[str, Any], autonomy_for: AutonomyFor | None) -> Autonomy:
    """The autonomy of the SOP's intent (m5b-plan §4.8): `autonomy_for(intent)` when set, else
    the SOP registry's `default_autonomy`. An `autonomy_for` that raises, or a level outside
    L0..L3, fails closed at L0 (the gate then never answers `auto`)."""
    if autonomy_for is None:
        return default_sop_registry().get(str(sop["sop_id"])).default_autonomy
    try:
        # the lookup is outside the type system's reach (settings, M7.3): judge what it returns
        level = cast(object, autonomy_for(str(sop["intent"])))
    except Exception as err:
        _log.warning("risk_gate_autonomy_unavailable", error=type(err).__name__)
        return FAIL_CLOSED_AUTONOMY
    if not isinstance(level, str) or level not in LEVELS:
        _log.warning("risk_gate_autonomy_invalid", level=repr(level)[:16])
        return FAIL_CLOSED_AUTONOMY
    return cast(Autonomy, level)


def action_amount(action: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The money amount of a proposed action: `payload.amount`, else `amount`; None without."""
    payload: object = action.get("payload")
    raw: object = None
    if isinstance(payload, Mapping):
        raw = cast(Mapping[str, Any], payload).get("amount")
    if raw is None:
        raw = action.get("amount")
    return cast(Mapping[str, Any], raw) if isinstance(raw, Mapping) else None


def amount_matches(action: Mapping[str, Any], verdict: PolicyVerdict) -> bool:
    """The action's amount equals the verdict's eligible amount (minor units and currency)."""
    eligible = verdict.computed.get("eligible_amount")
    proposed = action_amount(action)
    if not isinstance(eligible, Money) or proposed is None:
        return False
    minor, currency = proposed.get("amount_minor"), proposed.get("currency")
    return (
        isinstance(minor, int)
        and not isinstance(minor, bool)
        and minor == eligible.amount_minor
        and currency == eligible.currency
    )


SEND_DOCUMENT = "send_document"
# `agent.sop.steps.RECIPIENT_CONTACT_ID`: set by code after the contact lookup found a VERIFIED
# contact of the acting buyer with the requested address (never a model-stated value)
RECIPIENT_CONTACT_ID = "recipient_contact_id"
UNVERIFIED_RECIPIENT = "unverified_recipient"


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _map(value: object) -> Mapping[str, Any]:
    return cast(Mapping[str, Any], value) if isinstance(value, Mapping) else {}


def document_send_checks(
    action: Mapping[str, Any], sop: Mapping[str, Any], state: TicketState
) -> tuple[bool, bool]:
    """(recipient_verified, document_issued) of a `send_document`, by code from typed results
    only (owner ruling 2026-12-21): the recipient `to_contact_id` is the verified sender's own
    contact id (identify_sender's contact lookup) or the contact id the SOP's lookup of a named
    recipient returned, the sender being a verified contact of the ticket's buyer; the document
    type is one the `list_documents` result of the action's order lists as issued. Anything
    else is (False, False) or partly False: the gate then asks a supervisor."""
    payload = _map(action.get("payload"))
    facts = _map(sop.get("facts"))
    identity = run_identity_from_state(state)
    sender = _map(state.get("sender"))
    to_contact = _str(payload.get("to_contact_id"))
    known = {
        c
        for c in (_str(sender.get("contact_id")), _str(facts.get(RECIPIENT_CONTACT_ID)))
        if c is not None
    }
    recipient_verified = (
        identity.sender_verified
        and identity.acting_buyer_id is not None
        and state.get("may_change_ticket") is not False
        and sop.get("review_reason") != UNVERIFIED_RECIPIENT
        and to_contact is not None
        and to_contact in known
    )
    order = _map(facts.get("order"))
    so_no = _str(payload.get("so_no")) or _str(action.get("so_no"))
    doc_type = _str(payload.get("doc_type"))
    document_issued = (
        doc_type is not None
        and so_no is not None
        and so_no == _str(order.get("so_no"))
        and doc_type in documents_issued(facts.get("documents"))
    )
    return recipient_verified, document_issued


def decide(
    action: Mapping[str, Any], state: TicketState, *, autonomy_for: AutonomyFor | None = None
) -> GateDecision:
    try:
        sop = (state.get("sop_results") or [])[int(action["sop_ordinal"])]
        default_sop_registry().get(str(sop["sop_id"]))  # an unknown SOP is unreadable
        raw_verdict = sop.get("verdict")
        verdict = None if raw_verdict is None else PolicyVerdict.model_validate(raw_verdict)
        so_no = action.get("so_no")
        amount: Mapping[str, Any] = action_amount(action) or {}
        gate_action = GateAction(
            action_type=str(action["action_type"]),
            tier=action["tier"],
            entity_type="order" if so_no else None,
            entity_id=so_no,
            amount_minor=amount.get("amount_minor"),
            currency=amount.get("currency"),
        )
    except Exception as err:
        _log.warning("risk_gate_unreadable_action", error=type(err).__name__)
        return UNREADABLE
    identity = run_identity_from_state(state)
    recipient_verified = document_issued = False
    if gate_action.action_type == SEND_DOCUMENT:
        recipient_verified, document_issued = document_send_checks(action, sop, state)
    decision = gate(
        gate_action,
        verdict=verdict,
        autonomy=autonomy_of(sop, autonomy_for),
        flags=run_flags(state),
        sender_verified=identity.sender_verified,
        budget_exceeded=False,
        recipient_verified=recipient_verified,
        document_issued=document_issued,
    )
    if (
        decision.outcome in ("auto", "approval")
        and gate_action.action_type in MONEY_ACTIONS
        and verdict is not None
        and verdict.decision in BAND_VERDICTS
        and not amount_matches(action, verdict)
    ):
        return AMOUNT_BLOCK
    return decision


def decided_event(
    state: TicketState, action: Mapping[str, Any], decision: GateDecision
) -> dict[str, Any]:
    """Payload of `risk_gate.decided`: ids, codes and roles only."""
    return {
        "message_id": state["message_id"],
        "action_type": str(action.get("action_type")),
        "entity_id": action.get("so_no"),
        "idempotency_key": action.get("idempotency_key"),
        "outcome": decision.outcome,
        "approvers": sorted(decision.approvers),
        "reasons": list(decision.reasons),
        "review_reason": review_reason([decision]),
    }


def version_tuple(value: object) -> tuple[int, int] | None:
    """("MAJOR", "MINOR") of a graph version as integers, or None."""
    if not isinstance(value, str) or "." not in value:
        return None
    major, minor = value.split(".", 1)
    try:
        return int(major), int(minor)
    except ValueError:
        return None


def is_legacy(state: Mapping[str, Any]) -> bool:
    """A run that started under graph 1.0/1.1 (m5b-plan §4.1 S2): routed by the M5a rule, it never
    enters the approval nodes. A run without a version is not legacy."""
    version = version_tuple(state.get("graph_version"))
    return version is not None and version < APPROVAL_GRAPH


def gate_reason(state: Mapping[str, Any], decisions: Sequence[GateDecision]) -> str | None:
    """Rules 1 and 2 of m5b-plan §4.2 (graph 1.2): any `escalate` or a run flag `sanctions_hit`
    → `escalation_required`; else an SOP review reason or any `block` → the most severe of
    `action_blocked` > the SOP reason (decision 40, D4: a partly invalid run executes nothing).
    A missing fact of another subtask does not keep an action from its approver (owner
    2026-12-24)."""
    outcomes = {d.outcome for d in decisions}
    if "escalate" in outcomes or SANCTIONS_HIT in run_flags(cast(TicketState, state)):
        return ESCALATION_REQUIRED
    if "block" in outcomes:
        return ACTION_BLOCKED
    sop_reason = state.get("review_reason")
    if sop_reason == NEEDS_INFO and decisions:
        return None  # another question of the mail lacks a fact: the reply asks for it
    return sop_reason if isinstance(sop_reason, str) and sop_reason else None


def decision_json(
    decision: GateDecision,
    action: Mapping[str, Any] | None = None,
    auto_execute_actions: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """The router's record of one decision. `auto_execute` (M6.1c, owner decision 3) is set
    only when the outcome is `auto` AND the action's type is in the worker's own allowlist
    (`GraphDeps.auto_execute_actions`); an entry without it counts as false."""
    out: dict[str, Any] = {
        "outcome": decision.outcome,
        "approvers": sorted(decision.approvers),
        "reasons": list(decision.reasons),
    }
    if (
        action is not None
        and decision.outcome == "auto"
        and str(action.get("action_type")) in auto_execute_actions
    ):
        out["auto_execute"] = True
    return out


async def _actionable_reason(
    session: AsyncSession, state: TicketState, actions: Sequence[Mapping[str, Any]]
) -> str | None:
    """Rules 3 and 4 of m5b-plan §4.2, read in the node's effect transaction (ticket row locked):
    a ticket that is not agent-actionable → `agent_not_actionable`; a pending request of another
    message of the ticket for the same (action_type, entity) → `approval_pending`."""
    ticket = await session.get(Ticket, UUID(state["ticket_id"]), with_for_update=True)
    if ticket is None or not agent_actionable(ticket.status, ticket.assignee_id, ticket.flags):
        return AGENT_NOT_ACTIONABLE
    pending = await pending_entities(session, ticket.id, UUID(state["message_id"]))
    if any((str(a.get("action_type")), entity_of(a)) in pending for a in actions):
        return APPROVAL_PENDING
    return None


async def risk_gate(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    actions = list(state.get("proposed_actions") or [])
    autonomy_for = run_context(config).deps.autonomy_for
    auto_execute = run_context(config).deps.auto_execute_actions
    decisions = [decide(a, state, autonomy_for=autonomy_for) for a in actions]
    legacy = is_legacy(state)
    reason = review_reason(decisions) if legacy else gate_reason(state, decisions)
    round_ = int(state.get("approval_round") or 0)

    async def write(session: AsyncSession) -> dict[str, Any]:
        found = reason
        for action, decision in zip(actions, decisions, strict=True):
            await append_event(
                session,
                ticket_id=UUID(state["ticket_id"]),
                type=EVENT_DECIDED,
                actor=ACTOR,
                payload=decided_event(state, action, decision),
            )
        update: dict[str, Any] = {"path": [NAME]}
        if not legacy:
            update["gate_decisions"] = [
                decision_json(d, a, auto_execute) for a, d in zip(actions, decisions, strict=True)
            ]
            if found is None and actions:
                found = await _actionable_reason(session, state, actions)
        if found is not None or (not legacy and state.get("review_reason") == NEEDS_INFO):
            update["review_reason"] = found
        return update

    result = await record_effect(run_context(config), NAME, write, seq=round_)
    _log.info(
        "risk_gate",
        ticket_id=state["ticket_id"],
        actions=len(decisions),
        outcomes=sorted({d.outcome for d in decisions}),
        review_reason=result.get("review_reason"),
        round=round_,
    )
    return result


__all__ = [
    "ACTION_BLOCKED",
    "ACTION_PROPOSED",
    "AGENT_NOT_ACTIONABLE",
    "AMOUNT_MISMATCH",
    "APPROVAL_PENDING",
    "ESCALATION_REQUIRED",
    "EVENT_DECIDED",
    "NAME",
    "action_amount",
    "amount_matches",
    "autonomy_of",
    "decide",
    "decided_event",
    "decision_json",
    "document_send_checks",
    "gate_reason",
    "is_legacy",
    "review_reason",
    "risk_gate",
    "run_flags",
    "version_tuple",
]
