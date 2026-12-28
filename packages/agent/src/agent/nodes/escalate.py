"""Node `escalate` (m5b-plan §4.2, §6.1, §6.3; M5.5): the compliance case of one message.

Reached from `identify_sender` (sanctions screen hit, §6.2: before any classification),
`plan_subtasks` (a subtask of tier R4: `payment_details_change`, `legal_or_chargeback`; before any
SOP runs, so no SOP model call and no tool call), `risk_gate` (an action outcome `escalate`:
`tier_r4`, `verdict_escalate`, `sanctions_hit`) and `revalidate` (a fresh `escalate` verdict). It
always continues to `update_ticket`.

Triggers (§6.1): all reasons are recorded, in the table order `REASON_ORDER`; the ticket's status
reason is the first of them (`first_reason`). Detection uses only the existing classification
output and deterministic code (D-NOMODEL): no model is asked anything here.

One recorded effect (seq 0: once per message; exactly-once, ruling B) in one fenced transaction
with the ticket row locked:
- a message that may change the ticket (§6.3): status `escalated` (from any status but `closed`;
  an escalated ticket stays so, its status reason becomes this message's), `status_reason`,
  `escalated_to = 'compliance'`, the priority at least `high` and a due time by the hours of
  FR-SLA-01 from the receipt of the message, an earlier due time stays (M10.4: also a sanctions
  match, which is never classified; a raised priority writes `ticket.priority_raised`),
  and for an R4 intent the ticket's primary intent is that intent;
  a sanctions hit sets the ticket flag `sanctions_hit` (once) and writes `ticket.sanctions_hit`
  {message_id, matched, list_version}; `legal_or_chargeback` adds the watcher `role:supervisor`;
  event `ticket.escalated` {message_id, to, reasons, case_file_id, watchers, open_approvals,
  priority, sla_due_at};
- a message that may not change the ticket (an outsider's on an existing ticket): no status or
  field change; ticket flag `escalation_signal` (once) and event `ticket.escalation_signal`
  {message_id, reasons}; the ticket is then not agent-actionable (§4.2 rule 3);
- always: one case file (`app.case_files`, one per message; no body text) and notifications
  (kind `escalation`) to `pool:compliance`, plus `pool:supervisor` for `legal_or_chargeback`.
Every event has actor `system` (deterministic code). The raw MIME of the message (for the
case-file headers) is read before the transaction.

M6.2a (input guards): the run's `input_guards` add their triggers (R4 wording:
`payment_details_change`, `legal_or_chargeback`; BEC content: `bec_suspected`, which also puts the
ticket flag `bec_suspected` once); a destination screen hit of `sop_decide` arrives as
`sanctions_screen` like the text screen's. The case file's `payload.signals` lists the signals
that are no trigger: `reply_to_differs` when a Reply-To mailbox is not a From mailbox (owner
clarification 2: Reply-To alone never escalates; it is recorded here); [] when there is none.

No reply: this node never sends mail and calls no tool. The run's review reason is
`escalation_required` (as in M5.4c), so `update_ticket` still applies an accepted classification
(priority and SLA) for a sender who may change the ticket.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from langchain_core.runnables import RunnableConfig
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.approvals import AWAITING, pending_of_ticket
from agent.deps import load_message, record_effect, run_context
from agent.nodes.guard_input import escalation_reasons
from agent.nodes.identify_sender import raw_header_values
from agent.nodes.update_ticket import EVENT_PRIORITY_RAISED, SLA_BUSINESS_HOURS
from agent.state import TicketState
from common.approvals.models import CaseFile, Notification
from common.logging import get_logger
from common.storage import raw_mime_key
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket
from common.tickets.priority import raise_priority
from common.tickets.service import set_status
from common.tickets.status import TicketStatus, can_transition
from common.time import BusinessCalendar
from guards.authres import claimed_authserv_id
from guards.bec import REPLY_TO_DIFFERS, reply_to_differs

NAME = "escalate"
ACTOR = "system"  # deterministic code (owner ruling 1, 2026-12-17)
ESCALATION_REQUIRED = "escalation_required"  # the run's review reason after this node
ESCALATED_TO = "compliance"
MIN_PRIORITY = "high"
R4_TIER = 4

PAYMENT_DETAILS_CHANGE = "payment_details_change"
LEGAL_OR_CHARGEBACK = "legal_or_chargeback"
TIER_R4 = "tier_r4"
SANCTIONS_HIT = "sanctions_hit"
VERDICT_ESCALATE = "verdict_escalate"
BEC_SUSPECTED = "bec_suspected"
# m5b-plan §6.1, table order: the status reason of several triggers is the first of these.
REASON_ORDER: tuple[str, ...] = (
    PAYMENT_DETAILS_CHANGE,
    LEGAL_OR_CHARGEBACK,
    TIER_R4,
    SANCTIONS_HIT,
    VERDICT_ESCALATE,
    BEC_SUSPECTED,
)
# The two intents whose SOP's max risk is R4 (intent id = reason code).
R4_REASONS: frozenset[str] = frozenset({PAYMENT_DETAILS_CHANGE, LEGAL_OR_CHARGEBACK})

SANCTIONS_FLAG = "sanctions_hit"
BEC_FLAG = "bec_suspected"
SIGNAL_FLAG = "escalation_signal"
EVENT_ESCALATED = "ticket.escalated"
EVENT_SANCTIONS_HIT = "ticket.sanctions_hit"
EVENT_SIGNAL = "ticket.escalation_signal"
NOTIFICATION_KIND = "escalation"
COMPLIANCE_POOL = "pool:compliance"
SUPERVISOR_POOL = "pool:supervisor"
SUPERVISOR_WATCHER = "role:supervisor"
ENTITY_KEYS = ("so_numbers", "po_numbers", "invoice_numbers", "bl_numbers", "container_numbers")

_log = get_logger(__name__)


def first_reason(reasons: Iterable[str]) -> str:
    """The status reason of several triggers: the first in table order. An unknown trigger or
    none at all is refused, never guessed."""
    found = list(reasons)
    if not found:
        raise ValueError("an escalation needs at least one reason")
    unknown = sorted(set(found) - set(REASON_ORDER))
    if unknown:
        raise ValueError(f"unknown escalation reason(s): {', '.join(unknown)}")
    return min(found, key=REASON_ORDER.index)


def reason_of_intent(intent: str) -> str | None:
    """The reason code of an R4 intent (`payment_details_change`, `legal_or_chargeback`), else
    None."""
    return intent if intent in R4_REASONS else None


def _gate_reasons(state: TicketState) -> set[str]:
    """Reasons of the gate's `escalate` outcomes of this round (`tier_r4`, `sanctions_hit`,
    `verdict_escalate`)."""
    found: set[str] = set()
    for decision in state.get("gate_decisions") or []:
        if decision.get("outcome") != "escalate":
            continue
        for reason in cast(Sequence[str], decision.get("reasons") or []):
            if reason in REASON_ORDER:
                found.add(reason)
    return found


def reasons_of(state: TicketState, ticket_flags: Iterable[str]) -> list[str]:
    """Every trigger of this run, in table order (m5b-plan §6.1). A route here with no trigger
    found in the state (a fresh `escalate` verdict at `revalidate`) is `verdict_escalate`."""
    found: set[str] = set()
    screen = state.get("sanctions_screen") or {}
    if screen.get("hit") is True:
        found.add(SANCTIONS_HIT)
    for subtask in state.get("subtasks") or []:
        if int(subtask.get("risk_tier") or 0) >= R4_TIER:
            found.add(reason_of_intent(str(subtask.get("intent"))) or TIER_R4)
    found |= _gate_reasons(state)
    found |= {r for r in escalation_reasons(state) if r in REASON_ORDER}  # M6.2a input guards
    if BEC_SUSPECTED in set(state.get("flags") or []) | set(ticket_flags):
        found.add(BEC_SUSPECTED)
    if not found:
        found.add(VERDICT_ESCALATE)
    return sorted(found, key=REASON_ORDER.index)


def _intents(state: TicketState) -> dict[str, Any] | None:
    classification = state.get("classification")
    if not classification:
        return None

    def score(item: Mapping[str, Any]) -> dict[str, Any]:
        return {"intent": item.get("intent"), "confidence": item.get("confidence")}

    secondary = cast(Sequence[Mapping[str, Any]], classification.get("secondary") or [])
    return {
        "primary": score(cast(Mapping[str, Any], classification.get("primary") or {})),
        "secondary": [score(s) for s in secondary],
    }


def _entities(state: TicketState) -> dict[str, Any]:
    classification = state.get("classification") or {}
    entities = cast(Mapping[str, Any], classification.get("entities") or {})
    return {key: list(entities.get(key) or []) for key in ENTITY_KEYS}


def _sop_facts(state: TicketState) -> list[dict[str, Any]]:
    return [
        {
            "sop_id": r.get("sop_id"),
            "sop_version": r.get("sop_version"),
            "ordinal": r.get("ordinal"),
            "facts": r.get("facts") or {},
        }
        for r in state.get("sop_results") or []
    ]


def _proposed(state: TicketState) -> list[dict[str, Any]]:
    return [
        {
            "action_type": a.get("action_type"),
            "tier": a.get("tier"),
            "entity_id": a.get("so_no"),
            "amount": cast(Mapping[str, Any], a.get("payload") or {}).get("amount"),
            "idempotency_key": a.get("idempotency_key"),
        }
        for a in state.get("proposed_actions") or []
    ]


def _verdicts(state: TicketState) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for result in state.get("sop_results") or []:
        verdict = cast(Mapping[str, Any] | None, result.get("verdict"))
        if not verdict:
            continue
        found.append(
            {
                "policy_id": verdict.get("policy_id"),
                "policy_version": verdict.get("policy_version"),
                "decision": verdict.get("decision"),
                "rule_ids": list(verdict.get("rule_ids") or []),
            }
        )
    return found


def _headers(raw: bytes, authserv_id: str) -> dict[str, Any]:
    """The raw From, Reply-To and our topmost Authentication-Results (or None)."""
    ours = authserv_id.strip().lower()
    auth = next(
        (
            v
            for v in raw_header_values(raw, "Authentication-Results")
            if claimed_authserv_id(v) == ours
        ),
        None,
    )
    from_values = raw_header_values(raw, "From")
    reply_to = raw_header_values(raw, "Reply-To")
    return {
        "from_header": from_values[0] if from_values else None,
        "reply_to": reply_to[0] if reply_to else None,
        "authentication_results": auth,
    }


def signals_of(raw: bytes) -> list[str]:
    """Case-file signals that are no trigger (M6.2a): `reply_to_differs` when a Reply-To
    mailbox is not a From mailbox."""
    differs = reply_to_differs(raw_header_values(raw, "From"), raw_header_values(raw, "Reply-To"))
    return [REPLY_TO_DIFFERS] if differs else []


def case_file_payload(
    state: TicketState,
    *,
    ticket: Ticket,
    message: Message,
    headers: Mapping[str, Any],
    reasons: Sequence[str],
    signals: Sequence[str] = (),
) -> dict[str, Any]:
    """`app.case_files.payload` (m5b-plan §6.3): ids, codes and headers; never body text."""
    sender = state.get("sender") or {}
    return {
        "ticket_no": ticket.ticket_no,
        "message_id": state["message_id"],
        "received_at": message.received_at.isoformat(),
        "intents": _intents(state),
        "reasons": list(reasons),
        "flags": sorted(set(state.get("flags") or []) | set(ticket.flags)),
        "sender": {
            **headers,
            "verified": bool(sender.get("verified", False)),
            "verification_reasons": list(sender.get("reasons") or []),
            "contact_id": sender.get("contact_id"),
            "buyer_id": sender.get("buyer_id"),
        },
        "entities": _entities(state),
        "sop_facts": _sop_facts(state),
        "proposed_actions": _proposed(state),
        "verdicts": _verdicts(state),
        "signals": list(signals),
    }


async def _add_watcher(session: AsyncSession, ticket_id: UUID, watcher: str, reason: str) -> None:
    await session.execute(
        text(
            "INSERT INTO app.ticket_watchers (ticket_id, watcher, reason)"
            " VALUES (:t, :w, :r) ON CONFLICT (ticket_id, watcher) DO NOTHING"
        ),
        {"t": ticket_id, "w": watcher, "r": reason},
    )


async def _make_urgent(
    session: AsyncSession, ticket: Ticket, message: Message, calendar: BusinessCalendar
) -> None:
    """The priority at least `MIN_PRIORITY` and its due time; both only become more urgent."""
    old_priority, old_due = ticket.priority, ticket.sla_due_at
    priority = raise_priority(old_priority, MIN_PRIORITY)
    hours = timedelta(hours=SLA_BUSINESS_HOURS[priority])
    due = calendar.add_business_hours(message.received_at, hours)
    if old_due is not None:
        due = min(old_due, due)
    ticket.priority, ticket.sla_due_at = priority, due
    if old_priority is None or old_priority == priority:
        return
    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT_PRIORITY_RAISED,
        actor=ACTOR,
        payload={
            "from": old_priority,
            "to": priority,
            "message_id": str(message.id),
            "sla_due_at_from": None if old_due is None else old_due.isoformat(),
            "sla_due_at_to": due.isoformat(),
        },
    )


async def _escalate_ticket(
    session: AsyncSession,
    state: TicketState,
    ticket: Ticket,
    message: Message,
    reasons: Sequence[str],
    case_file_id: UUID,
    calendar: BusinessCalendar,
) -> None:
    """§6.3 for a message that may change the ticket."""
    reason = first_reason(reasons)
    message_id = state["message_id"]
    if SANCTIONS_HIT in reasons:
        screen = state.get("sanctions_screen") or {}
        if SANCTIONS_FLAG not in ticket.flags:
            ticket.flags = [*ticket.flags, SANCTIONS_FLAG]
        await append_event(
            session,
            ticket_id=ticket.id,
            type=EVENT_SANCTIONS_HIT,
            actor=ACTOR,
            payload={
                "message_id": message_id,
                "matched": list(screen.get("matched") or []),
                "list_version": screen.get("list_version"),
            },
        )
    if BEC_SUSPECTED in reasons and BEC_FLAG not in ticket.flags:
        ticket.flags = [*ticket.flags, BEC_FLAG]
    current = TicketStatus(ticket.status)
    if current is TicketStatus.ESCALATED:
        ticket.status_reason = reason  # an escalated ticket stays so; this message's reason
    elif can_transition(current, TicketStatus.ESCALATED):
        await set_status(session, ticket, TicketStatus.ESCALATED, reason=reason, actor=ACTOR)
    else:  # closed: nothing threads onto it; logged, never forced
        _log.warning("escalate_status_kept", ticket_id=str(ticket.id), status=ticket.status)
    if current is not TicketStatus.CLOSED:
        await _make_urgent(session, ticket, message, calendar)
    ticket.escalated_to = ESCALATED_TO
    if reason in R4_REASONS and ticket.primary_intent not in (None, reason):
        ticket.primary_intent = reason  # the case is about this intent now
    watchers: list[str] = []
    if LEGAL_OR_CHARGEBACK in reasons:
        await _add_watcher(session, ticket.id, SUPERVISOR_WATCHER, LEGAL_OR_CHARGEBACK)
        watchers.append(SUPERVISOR_WATCHER)
    open_approvals = [
        str(r.id)
        for r in await pending_of_ticket(session, ticket.id)
        if r.status == AWAITING and str(r.message_id) != message_id
    ]
    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT_ESCALATED,
        actor=ACTOR,
        payload={
            "message_id": message_id,
            "to": ESCALATED_TO,
            "reasons": list(reasons),
            "case_file_id": str(case_file_id),
            "watchers": watchers,
            "open_approvals": open_approvals,
            "priority": ticket.priority,
            "sla_due_at": None if ticket.sla_due_at is None else ticket.sla_due_at.isoformat(),
        },
    )


async def _signal(
    session: AsyncSession, state: TicketState, ticket: Ticket, reasons: Sequence[str]
) -> None:
    """§6.3 for a message that may not change the ticket: a visible flag and its event only."""
    if SIGNAL_FLAG not in ticket.flags:
        ticket.flags = [*ticket.flags, SIGNAL_FLAG]
    await append_event(
        session,
        ticket_id=ticket.id,
        type=EVENT_SIGNAL,
        actor=ACTOR,
        payload={"message_id": state["message_id"], "reasons": list(reasons)},
    )


async def escalate(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    async with ctx.session() as session:  # a short read, closed before the object store
        raw_sha256 = (await load_message(session, state)).raw_sha256
    raw = b"" if raw_sha256 is None else await ctx.deps.object_store.get(raw_mime_key(raw_sha256))
    headers = _headers(raw, ctx.deps.authserv_id)
    signals = signals_of(raw)
    del raw
    may_change = state.get("may_change_ticket") is not False

    async def write(session: AsyncSession) -> dict[str, Any]:
        ticket = await session.get(
            Ticket, UUID(state["ticket_id"]), with_for_update=True, populate_existing=True
        )
        if ticket is None:
            raise RuntimeError("ticket of the run does not exist")
        message = await load_message(session, state)
        reasons = reasons_of(state, ticket.flags)
        case_file_id = uuid4()
        if may_change:
            await _escalate_ticket(
                session, state, ticket, message, reasons, case_file_id, ctx.deps.calendar
            )
        else:
            await _signal(session, state, ticket, reasons)
        session.add(
            CaseFile(
                id=case_file_id,
                ticket_id=ticket.id,
                message_id=message.id,
                created_at=ctx.deps.clock(),
                reasons=list(reasons),
                payload=case_file_payload(
                    state,
                    ticket=ticket,
                    message=message,
                    headers=headers,
                    reasons=reasons,
                    signals=signals,
                ),
            )
        )
        recipients = [COMPLIANCE_POOL]
        if LEGAL_OR_CHARGEBACK in reasons:
            recipients.append(SUPERVISOR_POOL)
        for recipient in recipients:
            session.add(
                Notification(
                    id=uuid4(), recipient=recipient, kind=NOTIFICATION_KIND, ticket_id=ticket.id
                )
            )
        await session.flush()
        _log.info(
            "escalated",
            ticket_id=str(ticket.id),
            message_id=state["message_id"],
            reasons=list(reasons),
            ticket_changed=may_change,
        )
        return {
            "path": [NAME],
            "review_reason": ESCALATION_REQUIRED,
            "escalation": {
                "reasons": list(reasons),
                "status_reason": first_reason(reasons),
                "case_file_id": str(case_file_id),
                "ticket_changed": may_change,
            },
        }

    return await record_effect(ctx, NAME, write)


__all__ = [
    "ESCALATION_REQUIRED",
    "NAME",
    "R4_REASONS",
    "REASON_ORDER",
    "case_file_payload",
    "escalate",
    "first_reason",
    "reason_of_intent",
    "reasons_of",
    "signals_of",
]
