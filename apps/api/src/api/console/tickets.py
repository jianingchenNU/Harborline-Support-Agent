# ruff: noqa: S608 - the interpolated text is a module constant, never input
"""The ticket answers of the console, read from the rows (M7.B5; rest-api.md "Console").

Each query names the columns it reads, and each answer is built field by field from
`api.console.models`, so a value that is never returned has no way in. The number of statements
does not depend on the number of rows. Text of an email or a draft is passed on as it is stored.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.classification import Classification
from agent.held_reply import MESSAGE_SEQ
from agent.normalize.language import DEFAULT_LANGUAGE
from api.approvals.keys import is_overdue, key_states
from api.console import models as m
from api.console.citations import Citations
from api.console.events import shown_payload
from api.console.held import HELD_JOIN, load_held
from common.money import Money
from common.tickets.models import Ticket

LIST_PAGE = 50
EVENT_PAGE = 100
CASE_FILE_ROLES = frozenset({"supervisor", "compliance", "admin"})
# Flags that ask for a person on a ticket whose status may not (rest-api.md, "Queues")
REVIEW_FLAGS = (
    "unverified_reply",
    "cross_account_reference",
    "review_requested",
    "lookup_unavailable",
    "processing_stuck",
    "reply_uncertain",
    "escalation_signal",
)
SPECIALIST_KINDS = ("human_requested", "handoff")
DONE = frozenset({"resolved", "closed"})

# A person has the ticket, and a message came after they took it and after the last reply. By the
# ids of the events, not by time: the clock of the demo stands still.
_NEW_MESSAGE = (
    "(t.assignee_id IS NOT NULL AND"
    " coalesce((SELECT max(e.id) FROM app.ticket_events e WHERE e.ticket_id = t.id"
    " AND e.type = 'message.received'), 0) >"
    " coalesce((SELECT max(e.id) FROM app.ticket_events e WHERE e.ticket_id = t.id"
    " AND e.type IN ('ticket.taken_over', 'reply.sent')), 0))"
)
_REVIEW = (
    "(t.status = 'human_review' OR (t.status <> 'closed' AND t.assignee_id IS NULL"
    " AND t.flags ?| CAST(:review_flags AS text[])))"
)
_SPECIALIST = (
    "(t.assignee_id IS NULL AND t.status NOT IN ('resolved', 'closed')"
    " AND (t.flags ? 'human_requested' OR EXISTS (SELECT 1 FROM app.notifications n"
    " WHERE n.ticket_id = t.id AND n.recipient = 'pool:specialist'"
    " AND n.kind = ANY(CAST(:specialist_kinds AS text[])))))"
)
_QUEUE_PARAMS = {
    "review_flags": list(REVIEW_FLAGS),
    "specialist_kinds": list(SPECIALIST_KINDS),
}
# rest-api.md, "Queues"
_QUEUES: dict[m.TicketQueue, str] = {
    "to_do": f"(t.assignee_id IS NULL AND (t.status IN ('awaiting_approval', 'escalated')"
    f" OR {_REVIEW} OR {_SPECIALIST}))",
    "review": _REVIEW,
    "specialist": _SPECIALIST,
    "awaiting_approval": "t.status = 'awaiting_approval'",
    "escalated": "t.status = 'escalated'",
    "mine": "t.assignee_id = :me AND t.status <> 'closed'"
    f" AND (t.status <> 'resolved' OR {_NEW_MESSAGE})",
}
# The list goes down by this number, which is also the cursor: the highest `ticket_no` first, in
# "mine" the tickets with a new message before all others.
NEW_FIRST = 2**52
_POSITION = "t.ticket_no"
_POSITION_MINE = f"t.ticket_no + CASE WHEN {_NEW_MESSAGE} THEN {NEW_FIRST} ELSE 0 END"
# What a ticket of `to_do` waits for; the first that applies
_WAITS_FOR = (
    f"CASE WHEN NOT {_QUEUES['to_do']} THEN NULL"
    " WHEN t.status = 'escalated' THEN 'compliance'"
    " WHEN t.status = 'awaiting_approval' THEN 'approval'"
    f" WHEN {_SPECIALIST} THEN 'specialist'"
    " WHEN t.status = 'human_review' AND held.draft_id IS NOT NULL THEN 'held_reply'"
    " ELSE 'review' END"
)
_COUNTS = (
    f"SELECT (SELECT count(*) FROM app.tickets t WHERE {_QUEUES['to_do']}) AS to_do,"
    f" (SELECT count(*) FROM app.tickets t WHERE {_QUEUES['mine']}) AS mine"
)
_SUMMARY = (
    "SELECT t.id, t.ticket_no, t.status, t.status_reason, t.flags, t.priority, t.primary_intent,"
    " t.assignee_id, u.name AS assignee_name, t.sla_due_at, t.created_at, t.updated_at,"
    f" held.draft_id IS NOT NULL AS has_held_reply, {_NEW_MESSAGE} AS new_message,"
    f" {_WAITS_FOR} AS waits_for,"
    " {position} AS position"
    " FROM {source} t LEFT JOIN app.users u ON u.id::text = t.assignee_id" + HELD_JOIN
)
_ONE = text(_SUMMARY.format(source="app.tickets", position=_POSITION) + " WHERE t.id = :t")
_MESSAGES = text(
    "SELECT m.id, m.direction, m.channel, m.from_addr, m.to_addrs, m.subject, m.body_text,"
    " m.body_en, m.language, m.received_at, m.processed_at, m.sender_verified, m.buyer_id,"
    " m.auth_results -> 'reasons' AS reasons, m.classification"
    f" FROM app.messages m WHERE m.ticket_id = :t ORDER BY m.received_at, {MESSAGE_SEQ}, m.id"
)
_ATTACHMENTS = text(
    "SELECT a.message_id, a.id, a.filename, a.mime, a.size, a.quarantined, a.quarantine_reason,"
    " a.vision_summary FROM app.attachments a JOIN app.messages m ON m.id = a.message_id"
    " WHERE m.ticket_id = :t ORDER BY a.filename, a.id"
)
# The order of `held.HELD_JOIN`: the last one is the ticket's newest draft
_DRAFTS = text(
    "SELECT d.id, d.message_id, d.version, d.kind, d.status, d.language, d.subject, d.body_text,"
    " d.author, d.created_at, d.findings, d.citations, o.status AS mail_status, o.sent_at"
    " FROM app.reply_drafts d"
    " LEFT JOIN app.outbound_messages o ON o.draft_id = d.id AND o.kind = 'reply'"
    " WHERE d.ticket_id = :t ORDER BY d.created_at, d.version, d.id"
)
_APPROVALS = text(
    "SELECT r.id, r.message_id, r.round, r.tier, s.status, s.closure_reason,"
    " r.revision, r.approvers_required, r.requested_at, r.due_at, r.decided_at,"
    " coalesce(r.approved_actions, r.actions) AS actions"
    " FROM app.approval_requests r JOIN app.approval_status s ON s.id = r.id"
    " WHERE r.ticket_id = :t ORDER BY r.requested_at, r.round, r.id"
)
_EXECUTED = text(
    "SELECT id, at, payload FROM app.ticket_events"
    " WHERE ticket_id = :t AND type = 'action.executed' ORDER BY id"
)
_CASE_FILES = text(
    "SELECT f.id, f.message_id, f.created_at, f.reasons, f.payload FROM app.case_files f"
    " JOIN app.messages m ON m.id = f.message_id"
    f" WHERE f.ticket_id = :t ORDER BY f.created_at, {MESSAGE_SEQ}, f.id"
)
_EVENTS = text(
    "SELECT id, type, actor, at, payload, policy_version, trace_id FROM app.ticket_events"
    " WHERE ticket_id = :t AND id > :after ORDER BY id LIMIT :limit"
)
_TICKET = text("SELECT 1 FROM app.tickets WHERE id = :t")
_NAMES = text("SELECT id, name FROM app.users WHERE id = ANY(CAST(:ids AS uuid[]))")


# --- the list ---------------------------------------------------------------------------------
async def ticket_list(
    session: AsyncSession,
    *,
    now: datetime,
    user_id: UUID,
    queue: m.TicketQueue | None,
    status: str | None,
    reason: str | None,
    flag: str | None,
    before: int | None,
) -> m.TicketList:
    position = _POSITION_MINE if queue == "mine" else _POSITION
    where: list[str] = []
    params: dict[str, Any] = {"limit": LIST_PAGE + 1, "me": str(user_id), **_QUEUE_PARAMS}
    if queue is not None:
        where.append(_QUEUES[queue])
    for name, value, condition in (
        ("status", status, "t.status = :status"),
        ("reason", reason, "t.status_reason = :reason"),
        ("flag", flag, "t.flags ? CAST(:flag AS text)"),
        ("before", before, f"{position} < :before"),
    ):
        if value is not None:
            where.append(condition)
            params[name] = value
    page = (
        f"(SELECT t.*, {position} AS position FROM app.tickets t"
        + (" WHERE " + " AND ".join(where) if where else "")
        + " ORDER BY position DESC LIMIT :limit)"
    )
    summaries = _SUMMARY.format(source=page, position="t.position")
    # one statement, and a row with the counts also when the list is empty
    sql = (
        f"SELECT c.to_do, c.mine, s.* FROM ({_COUNTS}) c LEFT JOIN ({summaries}) s ON true"
        " ORDER BY s.position DESC"
    )
    found = (await session.execute(text(sql), params)).all()
    rows = [r for r in found if r.id is not None]
    items = [m.TicketSummary(**_summary(r, now)) for r in rows[:LIST_PAGE]]
    more = len(rows) > LIST_PAGE
    return m.TicketList(
        items=items,
        next_cursor=str(rows[LIST_PAGE - 1].position) if more else None,
        counts=m.TicketCounts(to_do=found[0].to_do, mine=found[0].mine),
    )


def _summary(r: Row[Any], now: datetime) -> dict[str, Any]:
    late = r.sla_due_at is not None and r.sla_due_at <= now and r.status not in DONE
    return {
        "id": r.id,
        "ticket_no": r.ticket_no,
        "status": r.status,
        "status_reason": r.status_reason,
        "flags": r.flags,
        "priority": r.priority,
        "primary_intent": r.primary_intent,
        "assignee": None
        if r.assignee_id is None
        else m.Assignee(user_id=r.assignee_id, name=r.assignee_name),
        "sla_due_at": r.sla_due_at,
        "overdue": late,
        "has_held_reply": r.has_held_reply,
        "new_message": r.new_message,
        "waits_for": r.waits_for,
        "created_at": r.created_at,
        "updated_at": r.updated_at,
    }


# --- one ticket -------------------------------------------------------------------------------
async def ticket_detail(
    session: AsyncSession,
    ticket_id: UUID,
    *,
    roles: frozenset[str],
    now: datetime,
    wall_now: Callable[[], datetime],
    buyer_names: Mapping[str, str],
) -> m.TicketDetail | None:
    params = {"t": ticket_id}
    row = (await session.execute(_ONE, params | _QUEUE_PARAMS)).one_or_none()
    if row is None:
        return None
    ticket = await session.get_one(Ticket, ticket_id)
    messages = (await session.execute(_MESSAGES, params)).all()
    attachments = (await session.execute(_ATTACHMENTS, params)).all()
    drafts = (await session.execute(_DRAFTS, params)).all()
    approvals = (await session.execute(_APPROVALS, params)).all()
    executed = (await session.execute(_EXECUTED, params)).all()
    case_files = (await session.execute(_CASE_FILES, params)).all()
    keys = await key_states(session, [(r.id, ticket_id, r.revision) for r in approvals], now=now)
    names = await _names(session, [d.author for d in drafts])
    sources = await Citations.load(session, [d.citations for d in drafts])
    return m.TicketDetail(
        **_summary(row, now),
        read_at=now,
        language=ticket.language,
        buyer_id=ticket.buyer_id,
        buyer_name=buyer_names.get(ticket.buyer_id or ""),
        escalated_to=ticket.escalated_to,  # pyright: ignore[reportArgumentType] - a CHECK
        messages=[_message(r, ticket.buyer_id, attachments) for r in messages],
        drafts=[_draft(r, names, sources) for r in drafts],
        held_reply=await _held_reply(session, ticket, wall_now),
        approvals=[
            m.TicketApproval(
                id=r.id,
                message_id=r.message_id,
                round=r.round,
                tier=r.tier,
                status=r.status,
                closure_reason=r.closure_reason,
                revision=r.revision,
                action_types=[a["action_type"] for a in r.actions],
                approvers_required=r.approvers_required,
                keys_given=keys[r.id].given(),  # pyright: ignore[reportArgumentType] - a CHECK
                keys_missing=keys[r.id].missing(r.approvers_required),  # pyright: ignore[reportArgumentType]
                requested_at=r.requested_at,
                due_at=r.due_at,
                overdue=is_overdue(r.status, r.due_at, now),
                decided_at=r.decided_at,
            )
            for r in approvals
        ],
        executed_actions=[_executed(r) for r in executed],
        case_files=m.CaseFiles(
            count=len(case_files),
            items=[_case_file(r) for r in case_files] if roles & CASE_FILE_ROLES else None,
        ),
    )


def _stored[M: BaseModel](model: type[M], value: object) -> M | None:
    """Stored model output; None when there is none or an older version wrote another shape."""
    try:
        return model.model_validate(value)
    except ValidationError:
        return None


def _message(
    r: Row[Any], ticket_buyer: str | None, attachments: Sequence[Row[Any]]
) -> m.TicketMessage:
    inbound = r.direction == "inbound"
    verified = r.sender_verified is True
    from_buyer = verified and r.buyer_id is not None and r.buyer_id == ticket_buyer
    return m.TicketMessage(
        id=r.id,
        direction=r.direction,
        channel=r.channel,
        from_addr=r.from_addr,
        to_addrs=r.to_addrs,
        subject=r.subject,
        body_text=r.body_text,
        body_en=r.body_en,
        # the rule of `agent.nodes.draft_reply.translated_from`
        translated=bool(r.body_en) and r.language not in (None, DEFAULT_LANGUAGE),
        language=r.language,
        received_at=r.received_at,
        processed_at=r.processed_at,
        sender_verified=verified if inbound else None,
        from_ticket_buyer=from_buyer if inbound else None,
        verification_reasons=(r.reasons or []) if inbound else [],
        classification=_stored(Classification, r.classification),
        attachments=[
            m.MessageAttachment(
                id=a.id,
                filename=a.filename,
                mime=a.mime,
                size=a.size,
                quarantined=a.quarantined,
                quarantine_reason=a.quarantine_reason,
                summary=_stored(m.PhotoSummary, a.vision_summary),
            )
            for a in attachments
            if a.message_id == r.id
        ],
    )


def _draft(r: Row[Any], names: Mapping[UUID, str], sources: Citations) -> m.TicketDraft:
    return m.TicketDraft(
        id=r.id,
        message_id=r.message_id,
        version=r.version,
        kind=r.kind,
        status=r.status,
        language=r.language,
        subject=r.subject,
        body_text=r.body_text,
        author=_actor(r.author, names),
        created_at=r.created_at,
        findings=[
            m.Finding(check=f["check"], detail=f["detail"], source=f.get("source"))
            for f in r.findings
        ],
        citations=sources.of(r.citations),
        delivery=None
        if r.mail_status is None
        else m.DraftDelivery(status=r.mail_status, sent_at=r.sent_at),
    )


async def _held_reply(
    session: AsyncSession, ticket: Ticket, wall_now: Callable[[], datetime]
) -> m.HeldReply | None:
    held = await load_held(session, ticket, wall_now=wall_now)
    if held is None:
        return None
    check = held.check
    return m.HeldReply(
        draft_id=held.draft_id,
        message_id=held.message_id,
        reason=held.reason,
        held_at=held.held_at,
        to_addr=held.to_addr,
        release_blocked_by=None
        if check.code is None
        else m.ReleaseBlock(code=check.code, reason=check.reason),
        can_discard=check.can_discard,
    )


def _executed(r: Row[Any]) -> m.ExecutedAction:
    p = r.payload
    return m.ExecutedAction(
        event_id=r.id,
        at=r.at,
        approval_id=p.get("approval_id"),
        round=p["round"],
        action_index=p["action_index"],
        action_type=p["action_type"],
        entity_id=p.get("entity_id"),
        outcome=p["outcome"],
        error_type=p.get("error_type"),
        code=p.get("code"),
        result_ids=p.get("result_ids") or {},
    )


def _case_file(r: Row[Any]) -> m.CaseFile:
    """The named keys of `agent.nodes.escalate.case_file_payload`."""
    p = r.payload
    sender = p.get("sender") or {}
    entities = p.get("entities") or {}
    intents = p.get("intents")
    return m.CaseFile(
        id=r.id,
        message_id=r.message_id,
        created_at=r.created_at,
        reasons=r.reasons,
        flags=p.get("flags") or [],
        signals=p.get("signals") or [],
        intents=None
        if intents is None
        else m.CaseIntents(
            primary=_intent(intents["primary"]),
            secondary=[_intent(i) for i in intents["secondary"]],
        ),
        sender=m.CaseSender(
            from_header=sender.get("from_header"),
            reply_to=sender.get("reply_to"),
            verified=sender.get("verified") is True,
            verification_reasons=sender.get("verification_reasons") or [],
        ),
        entities=m.CaseEntities(**{k: entities.get(k) or [] for k in m.CaseEntities.model_fields}),
        proposed_actions=[
            m.CaseAction(
                action_type=a.get("action_type"),
                tier=a.get("tier"),
                entity_id=a.get("entity_id"),
                amount=_stored(Money, a.get("amount")),
            )
            for a in p.get("proposed_actions") or []
        ],
        verdicts=[
            m.CaseVerdict(
                policy_id=v.get("policy_id"),
                policy_version=v.get("policy_version"),
                decision=v.get("decision"),
                rule_ids=v.get("rule_ids") or [],
            )
            for v in p.get("verdicts") or []
        ],
    )


def _intent(value: Mapping[str, Any]) -> m.CaseIntent:
    return m.CaseIntent(intent=value.get("intent"), confidence=value.get("confidence"))


# --- the audit trail --------------------------------------------------------------------------
async def ticket_events(
    session: AsyncSession, ticket_id: UUID, *, after: int, trace_url: str | None = None
) -> m.TicketEventList | None:
    if (await session.execute(_TICKET, {"t": ticket_id})).first() is None:
        return None
    params = {"t": ticket_id, "after": after, "limit": EVENT_PAGE + 1}
    rows = (await session.execute(_EVENTS, params)).all()
    page = rows[:EVENT_PAGE]
    names = await _names(session, [r.actor for r in page])
    return m.TicketEventList(
        items=[
            m.TicketEventItem(
                id=r.id,
                type=r.type,
                actor=_actor(r.actor, names),
                at=r.at,
                payload=shown_payload(r.type, r.payload),
                policy_version=r.policy_version,
                trace_id=r.trace_id,
                trace_url=f"{trace_url}/{r.trace_id}" if trace_url and r.trace_id else None,
            )
            for r in page
        ],
        next_cursor=str(page[-1].id) if len(rows) > EVENT_PAGE else None,
    )


# --- actors: `agent`, `system` or `user:<uuid>` -------------------------------------------------
def _user_id(actor: str) -> UUID | None:
    kind, _, rest = actor.partition(":")
    try:
        return UUID(rest) if kind == "user" else None
    except ValueError:
        return None


async def _names(session: AsyncSession, actors: Iterable[str]) -> dict[UUID, str]:
    ids = {i for i in map(_user_id, actors) if i is not None}
    if not ids:
        return {}
    return {r.id: r.name for r in await session.execute(_NAMES, {"ids": list(ids)})}


def _actor(actor: str, names: Mapping[UUID, str]) -> m.Actor:
    user_id = _user_id(actor)
    if user_id is not None:
        return m.Actor(type="user", user_id=user_id, name=names.get(user_id))
    # any other writer is code
    return m.Actor(type="agent" if actor == "agent" else "system", user_id=None, name=None)


__all__ = ["ticket_detail", "ticket_events", "ticket_list"]
