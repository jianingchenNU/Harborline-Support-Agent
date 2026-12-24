"""A person's text for the buyer, for the three places that take one (M7b.2, M7b.3): what the text
is checked against, read from the rows; the confirmation of an amount; and the new draft version.

A version's text never changes: a changed text is the next version of the message's reply, by the
person, and the earlier one stays readable as `superseded`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.drafting.facts import Fact, from_json
from agent.drafting.render import render_subject, split_signature, with_signature
from api.approvals.errors import ApiError
from api.auth import AuthenticatedUser
from api.person_text import BLOCK, Finding, action_amounts, reply_text_findings
from common.approvals.models import DECIDED_DRAFT_STATUSES, DraftSuggestion, ReplyDraft
from common.money import Money
from common.reply_numbers import ReplyEvidence, reply_evidence_from
from common.tickets.models import Message, Ticket
from common.time import utcnow
from policy.reply_amounts import confirmable

REPLY_TEXT_REJECTED = "reply_text_rejected"
CONFIRM_ROLES = frozenset({"supervisor", "finance"})
NO_DRAFT_LANGUAGE = "en"  # a text for a message with no draft
SUPERSEDED = "superseded"

# The actions that were carried out on the ticket after an approval, as approved
_EXECUTED = text(
    "SELECT coalesce(r.approved_actions, r.actions) -> CAST(e.payload ->> 'action_index' AS int)"
    " AS action FROM app.ticket_events e"
    " JOIN app.approval_requests r ON r.id::text = e.payload ->> 'approval_id'"
    " WHERE e.ticket_id = :t AND r.ticket_id = :t AND e.type = 'action.executed'"
    " AND e.payload ->> 'outcome' = 'ok'"
)
# Every action is proposed (`sop.action_proposed`) before anything else happens to it
_HAS_ACTION = text(
    "SELECT EXISTS (SELECT 1 FROM app.approval_requests WHERE message_id = :m) OR EXISTS ("
    " SELECT 1 FROM app.ticket_events WHERE ticket_id = :t AND type = 'sop.action_proposed'"
    " AND payload ->> 'message_id' = CAST(:mid AS text))"
)

# An action for the message that was not carried out: it waits, was rejected, expired, ended with a
# takeover or failed; or it was carried out with an amount that an approver had changed. What the
# agent's draft promised for it is approved by nobody.
_NOT_CARRIED_OUT = text(
    "SELECT EXISTS (SELECT 1 FROM app.approval_requests r WHERE r.message_id = :m"
    " AND (coalesce(r.approved_actions, r.actions) <> r.actions"
    " OR jsonb_array_length(coalesce(r.approved_actions, r.actions)) > ("
    " SELECT count(DISTINCT e.payload ->> 'action_index') FROM app.ticket_events e"
    " WHERE e.ticket_id = :t AND e.type = 'action.executed'"
    " AND e.payload ->> 'approval_id' = r.id::text AND e.payload ->> 'outcome' = 'ok')))"
    " OR EXISTS (SELECT 1 FROM app.ticket_events p WHERE p.ticket_id = :t"
    " AND p.type = 'sop.action_proposed' AND p.payload ->> 'message_id' = CAST(:mid AS text)"
    " AND NOT EXISTS (SELECT 1 FROM app.ticket_events e WHERE e.ticket_id = :t AND e.id > p.id"
    " AND e.type = 'action.executed' AND e.payload ->> 'outcome' = 'ok'))"
)


@dataclass(frozen=True, slots=True)
class TextContext:
    """What a text for `message_id` is checked against."""

    ticket_id: UUID
    message_id: UUID
    language: str | None
    recipient: str | None
    actions: Sequence[Mapping[str, Any]]
    verdicts: Sequence[Mapping[str, Any]]
    evidence: object
    agent_text: str | None
    has_action: bool  # then no amount can be confirmed
    facts: Sequence[Fact] = ()  # what the model's advice rests on


async def draft_language(session: AsyncSession, message_id: UUID) -> str:
    """The language of the message's latest draft (code decided it), for the checks and for the
    version that stores the text; a stored one that is unknown is returned as it is."""
    stmt = (
        select(ReplyDraft.language)
        .where(ReplyDraft.message_id == message_id)
        .order_by(ReplyDraft.version.desc())
        .limit(1)
    )
    found = (await session.execute(stmt)).first()
    return NO_DRAFT_LANGUAGE if found is None else found[0]


async def _agent_draft(session: AsyncSession, message_id: UUID) -> ReplyDraft | None:
    stmt = (
        select(ReplyDraft)
        .where(ReplyDraft.message_id == message_id, ReplyDraft.author == "agent")
        .order_by(ReplyDraft.version.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _requested_facts(session: AsyncSession, message_id: UUID) -> list[Fact]:
    """The records behind the newest draft a person asked for on the message (M8.0b)."""
    stmt = (
        select(DraftSuggestion.facts)
        .where(DraftSuggestion.message_id == message_id, DraftSuggestion.status == "ready")
        .order_by(DraftSuggestion.created_at.desc())
        .limit(1)
    )
    facts = from_json(await session.scalar(stmt))
    return [f for f in facts if not f.id.startswith("executed:")]


def _with_requested(snapshot: object, facts: Sequence[Fact], message_id: UUID) -> object:
    """The evidence of the agent's draft and that of a requested one; without the latter as it is.
    It only decides which dates and links get a warning. Its references stay out: they would let a
    bank detail pass that the buyer typed."""
    if not facts:
        return snapshot
    both = reply_evidence_from(
        facts=[f.content for f in facts if not f.id.startswith("kb:")],
        kb=[f.content for f in facts if f.id.startswith("kb:") and isinstance(f.content, str)],
        message_id=str(message_id),
    )
    both.identifiers.clear()
    try:
        agent = ReplyEvidence.from_json(snapshot, message_id=str(message_id))
    except ValueError:
        return both.to_json()
    both.dates |= agent.dates
    both.authorised_dates |= agent.authorised_dates
    both.identifiers |= agent.identifiers
    both.addresses |= agent.addresses
    return both.to_json()


async def text_context(
    session: AsyncSession,
    ticket_id: UUID,
    message_id: UUID,
    *,
    recipient: str | None,
    language: str | None = None,
    approved: Sequence[Mapping[str, Any]] | None = None,
    proposed: Sequence[Mapping[str, Any]] = (),
    verdicts: Sequence[Mapping[str, Any]] = (),
) -> TextContext:
    """`approved`: at an approval, the actions it approves, and `proposed` those the agent wrote
    its draft for; otherwise the ticket's executed actions count. The sentences of the agent's
    draft are trusted unless its own code checks found something, an amount was changed, or an
    action it wrote about was not carried out."""
    if approved is None:
        rows = await session.execute(_EXECUTED, {"t": ticket_id})
        actions = [cast(Mapping[str, Any], a) for a in rows.scalars() if isinstance(a, Mapping)]
    else:
        actions = list(approved)
    draft = await _agent_draft(session, message_id)
    trusted = (
        draft is not None
        and not any(f.get("source") == "code" for f in draft.findings)
        and (approved is None or action_amounts(approved) == action_amounts(proposed))
    )
    ids = {"t": ticket_id, "m": message_id, "mid": str(message_id)}
    if approved is None and await session.scalar(_NOT_CARRIED_OUT, ids):
        trusted = False
    requested = await _requested_facts(session, message_id)
    has_action = approved is not None or bool(await session.scalar(_HAS_ACTION, ids))
    return TextContext(
        ticket_id=ticket_id,
        message_id=message_id,
        language=language or await draft_language(session, message_id),
        recipient=recipient,
        actions=actions,
        verdicts=verdicts,
        evidence=_with_requested(
            None if draft is None else draft.evidence_snapshot, requested, message_id
        ),
        agent_text=split_signature(draft.body_text)[0] if draft and trusted else None,
        has_action=has_action,
        facts=_facts(draft, requested, actions, "executed" if approved is None else "approved"),
    )


def _facts(
    draft: ReplyDraft | None,
    requested: Sequence[Fact],
    actions: Sequence[Mapping[str, Any]],
    state: str,
) -> list[Fact]:
    """The records the agent's draft and a requested one were written from, and the
    actions of the context. A verdict is left out: it grants nothing that was not carried out
    or is approved with this text."""
    stored = [] if draft is None else from_json(draft.facts)
    records = [f for f in stored if not f.id.startswith(("verdict:", "executed:"))]
    known = {f.id for f in records}
    records += [f for f in requested if f.id not in known]
    return records + [Fact(f"{state}:{a.get('action_type')}", dict(a)) for a in actions]


def check_text(
    context: TextContext, reply_text: str, *, roles: Iterable[str], own_domains: Iterable[str]
) -> list[Finding]:
    """The findings of `api.person_text`; a promised amount that this person may confirm carries
    it as `confirmable`. The limit is for the whole reply: every promised amount counts, each time
    it is written, and above the limit none can be confirmed."""
    findings = reply_text_findings(
        reply_text,
        context.actions,
        language=context.language,
        verdicts=context.verdicts,
        recipient=context.recipient,
        own_domains=own_domains,
        evidence_snapshot=context.evidence,
        message_id=context.message_id,
        agent_text=context.agent_text,
    )
    promised = [(f, f.pop("amount"), f.pop("times")) for f in findings if "amount" in f]
    if context.has_action:
        return findings
    within = confirmable([Money(**amount) for _, amount, times in promised for _ in range(times)])
    for finding, amount, _ in promised:
        if not within:
            finding["detail"] += (
                " Nobody can confirm it here: the promised amounts of a reply may be at most"
                " USD 2,000 together, in a currency with a known rate."
            )
        elif CONFIRM_ROLES.isdisjoint(roles):
            finding["detail"] += " A supervisor or a finance user may confirm it."
        else:
            finding["confirmable"] = amount
            finding["detail"] += " You may also confirm it."
    return findings


def accepted_text(
    findings: Sequence[Finding], confirmed: Sequence[Money] = ()
) -> tuple[list[Money], list[Finding]]:
    """(the promised amounts the person confirmed, the findings to keep with the text), or
    `reply_text_rejected` with all findings when one still blocks."""
    given = [m.model_dump(mode="json") for m in confirmed]
    used = [f["confirmable"] for f in findings if f.get("confirmable") in given]
    if any(f["effect"] == BLOCK and f.get("confirmable") not in given for f in findings):
        raise ApiError(422, REPLY_TEXT_REJECTED, {"findings": list(findings)})
    kept = [
        {"check": f["check"], "detail": _with_passage(f), "source": "code"}
        for f in findings
        if f["effect"] != BLOCK
    ]
    return [Money(**a) for a in used], kept


def confirmed_payload(amounts: Sequence[Money]) -> dict[str, Any]:
    """What an event says of the amounts the person confirmed; nothing without one."""
    return {"confirmed_amounts": [a.model_dump(mode="json") for a in amounts]} if amounts else {}


def _with_passage(finding: Finding) -> str:
    passage = finding["passage"]
    return finding["detail"] if passage is None else f"{passage}: {finding['detail']}"


async def store_person_draft(
    session: AsyncSession,
    ticket: Ticket,
    message: Message,
    user: AuthenticatedUser,
    reply_text: str,
    *,
    status: str,
    language: str | None = None,
    signature: str | None = None,
    findings: Sequence[Mapping[str, str]] = (),
    draft_id: UUID | None = None,
) -> ReplyDraft:
    """`reply_text` as the next version of the message's reply. With a `signature` it is a reply of
    its own; without, a changed draft: it keeps the kind, the subject and the signature (with the
    AI sentence) of the latest one. The caller holds the ticket's lock. A draft that a person
    released or discarded keeps its status."""
    rows = (
        await session.scalars(
            select(ReplyDraft)
            .where(ReplyDraft.message_id == message.id)
            .order_by(ReplyDraft.version)
            .with_for_update()
        )
    ).all()
    latest = None
    if signature is None:
        latest = next((r for r in reversed(rows) if r.status != SUPERSEDED), None)
    for row in rows:
        if row.status not in DECIDED_DRAFT_STATUSES:
            row.status = SUPERSEDED
    if latest is not None:
        signature = split_signature(latest.body_text)[1]
    newest = await session.scalar(
        select(ReplyDraft.created_at)
        .where(ReplyDraft.ticket_id == ticket.id)
        .order_by(ReplyDraft.created_at.desc())
        .limit(1)
    )
    now = utcnow()
    draft = ReplyDraft(
        id=draft_id or uuid4(),
        ticket_id=ticket.id,
        message_id=message.id,
        version=(rows[-1].version if rows else 0) + 1,
        kind="reply" if latest is None else latest.kind,
        language=language or (rows[-1].language if rows else NO_DRAFT_LANGUAGE),
        subject=render_subject(ticket.ref, message.subject or "")
        if latest is None
        else latest.subject,
        body_text=with_signature(split_signature(reply_text)[0], signature),
        paragraphs=[],
        citations=[],
        commitments=[],
        status=status,
        author=f"user:{user.user_id}",
        edited_by=user.user_id,
        findings=[dict(f) for f in findings],
        # the text was judged by the evidence of the agent's draft
        evidence_snapshot=next(
            (r.evidence_snapshot for r in reversed(rows) if r.author == "agent"), None
        ),
        # the ticket's newest draft, whatever the clocks say (`held_reply.newest_draft_id`)
        created_at=now if newest is None else max(now, newest + timedelta(microseconds=1)),
    )
    session.add(draft)
    await session.flush()
    return draft


__all__ = [
    "REPLY_TEXT_REJECTED",
    "TextContext",
    "accepted_text",
    "check_text",
    "confirmed_payload",
    "draft_language",
    "store_person_draft",
    "text_context",
]
