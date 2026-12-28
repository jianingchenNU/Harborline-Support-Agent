"""Release and discard of a held reply (M7.B6; rest-api.md "Errors", "Repeating a decision",
"Held reply"). The API records a person's decision; it never sends and never claims a mail. The
job `worker.release.release_reply` checks everything again and sends, at most once.

One transaction per decision, under the ticket row's lock and then the recipient's advisory lock
(the order of `agent.nodes.send_reply`). The checks, in this order: role 403; the draft belongs to
the ticket 404; a decision that stands (the same one: the same 200, nothing written; the other one:
`already_decided`); newest draft `stale_draft`; then the one rule of the ticket page, the API and
the worker, `agent.release_policy.release_check` through `api.console.held.load_held`.

A release may carry a changed text (M7b.2): the checks of `api.person_draft` first, then the text is
the next version by this person, released in the place of the draft on screen, whose text stays
readable as `superseded`. The same request again gives the same answer.

A decision stands until the worker holds the released reply again (`draft.held` with a later time);
a discard stands for good. The code writes both times under the ticket lock and only forward: a
decision is later than the hold it decides, whatever the clock says.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, Path
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.drafting.render import split_signature
from agent.held_reply import newest_draft_id, reply_recipient
from agent.nodes.send_reply import lock_recipient
from api.approvals.errors import ApiError
from api.approvals.service import (
    GUARD_UNAVAILABLE,
    ReplyGuard,
    advisory_findings,
    approval_text_findings,
)
from api.auth import AuthenticatedUser, authenticated_user
from api.close_ticket import close_ticket
from api.console import models as m
from api.console.held import Held, load_held
from api.console.operations import RELEASERS, docs
from api.own_reply import own_reply_context, reply_target, store_own_reply
from api.person_draft import (
    TextContext,
    accepted_text,
    check_text,
    confirmed_payload,
    store_person_draft,
    text_context,
)
from api.person_text import BLOCK, DEFAULT_OWN_DOMAINS, Finding
from common.approvals.models import (
    DRAFT_DISCARDED,
    DRAFT_RELEASED,
    ReplyDecision,
    ReplyDraft,
)
from common.db import session_now
from common.logging import get_logger
from common.money import Money
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket

Decision = Literal["release", "discard"]
STATUS: dict[Decision, str] = {"release": DRAFT_RELEASED, "discard": DRAFT_DISCARDED}
EVENT: dict[Decision, str] = {"release": "reply.released", "discard": "draft.discarded"}

TicketId = Annotated[UUID, Path()]
DraftId = Annotated[UUID, Path()]

_log = get_logger(__name__)

# The decision that stands, if any
_STANDING = text(
    "SELECT r.decision FROM app.reply_decisions r JOIN app.reply_drafts d ON d.id = r.draft_id"
    " WHERE r.draft_id = :d AND (r.decision = 'discard' OR d.status IN ('released', 'discarded')"
    " OR NOT EXISTS (SELECT 1 FROM app.ticket_events e WHERE e.ticket_id = d.ticket_id"
    " AND e.type = 'draft.held' AND e.payload ->> 'draft_id' = d.id::text AND e.at >= r.at))"
    " ORDER BY r.decision = 'discard' DESC, r.at DESC LIMIT 1"
)


# The version that a release of the draft `d` with a changed text wrote
_EDITED = text(
    "SELECT d.id, d.body_text FROM app.ticket_events e"
    " JOIN app.reply_drafts d ON d.id::text = e.payload ->> 'draft_id'"
    " WHERE e.ticket_id = :t AND e.type = 'reply.released'"
    " AND e.payload ->> 'previous_draft_id' = CAST(:d AS text) ORDER BY e.id DESC LIMIT 1"
)


class ReleaseEnqueuer(Protocol):
    async def enqueue_release(self, draft_id: UUID) -> None: ...


async def decide(
    session: AsyncSession,
    user: AuthenticatedUser,
    ticket_id: UUID,
    draft_id: UUID,
    decision: Decision,
    comment: str,
    *,
    wall_now: Callable[[], datetime],
    reply_text: str | None = None,
    confirmed: Sequence[Money] = (),
    own_domains: Iterable[str] = DEFAULT_OWN_DOMAINS,
) -> UUID:
    """Record the decision, or raise `ApiError`; returns also when the same decision stands. The
    result is the draft that is decided: a new version when the text was changed.
    `wall_now`: the clock of the reply rate window."""
    if user.roles.isdisjoint(RELEASERS):
        raise ApiError(403, "role_not_permitted")
    ticket = await session.get(Ticket, ticket_id, with_for_update=True, populate_existing=True)
    draft = await session.get(ReplyDraft, draft_id, populate_existing=True)
    if ticket is None or draft is None or draft.ticket_id != ticket_id:
        raise ApiError(404, "not_found")
    message = await session.get_one(Message, draft.message_id)
    to_addr = reply_recipient(ticket, message)
    if to_addr is not None:
        await lock_recipient(session, to_addr)

    if reply_text is not None and _same(reply_text, draft.body_text):
        reply_text = None  # nothing was changed
    if reply_text is not None:
        edited = (
            await session.execute(_EDITED, {"t": ticket_id, "d": str(draft_id)})
        ).one_or_none()
        if edited is not None and _same(reply_text, edited.body_text):
            return edited.id
    standing: Decision | None = await session.scalar(_STANDING, {"d": draft_id})
    if standing is not None and (standing != decision or reply_text is not None):
        raise ApiError(409, "already_decided", {"status": STATUS[standing]})
    if standing is not None:
        return draft_id
    if await newest_draft_id(session, ticket_id) != draft_id:
        raise ApiError(409, "stale_draft")
    held = await load_held(session, ticket, wall_now=wall_now)
    if held is None or held.draft_id != draft_id:
        raise ApiError(409, "not_held")
    _check(held, decision)

    payload: dict[str, Any] = {"draft_id": str(draft_id), "reason": held.reason}
    if reply_text is None:
        draft.status = STATUS[decision]
    else:
        context = await text_context(session, ticket_id, message.id, recipient=to_addr)
        findings = check_text(context, reply_text, roles=user.roles, own_domains=own_domains)
        amounts, warnings = accepted_text(findings, confirmed)
        draft = await store_person_draft(
            session, ticket, message, user, reply_text, status=DRAFT_RELEASED, findings=warnings
        )
        payload |= {
            "draft_id": str(draft.id),
            "previous_draft_id": str(draft_id),
            "edited": True,
        } | confirmed_payload(amounts)
    session.add(
        ReplyDecision(
            draft_id=draft.id,
            ticket_id=ticket_id,
            user_id=user.user_id,
            pat_id=user.pat_id,
            decision=decision,
            hold_reason=held.reason,
            comment=comment,
            at=max(session_now(session), held.held_at + timedelta(microseconds=1)),
        )
    )
    await append_event(
        session,
        ticket_id=ticket_id,
        type=EVENT[decision],
        actor=f"user:{user.user_id}",
        payload=payload,
    )
    return draft.id


def _same(reply_text: str, stored: str) -> bool:
    return split_signature(reply_text)[0].strip() == split_signature(stored)[0].strip()


def _check(held: Held, decision: Decision) -> None:
    check = held.check
    if check.code == "not_held":
        raise ApiError(409, "not_held")
    if decision == "discard":
        if not check.can_discard:
            raise ApiError(409, "not_discardable", {"reason": check.reason or ""})
    elif check.code == "newer_message":
        raise ApiError(409, "newer_message")
    elif check.code is not None:
        raise ApiError(409, "not_releasable", {"reason": check.reason or ""})


def build_router(
    *,
    session_factory: Callable[[], AsyncSession],
    enqueuer: ReleaseEnqueuer,
    wall_clock: Callable[[], datetime],
    reply_guard: ReplyGuard | None = None,
    own_domains: Iterable[str] = DEFAULT_OWN_DOMAINS,
) -> APIRouter:
    router = APIRouter(prefix="/v1")
    domains = frozenset(own_domains)

    async def enqueue(draft_id: UUID) -> bool:
        """After the commit; a repeated release queues again ("Release again")."""
        try:
            await enqueuer.enqueue_release(draft_id)
        except Exception as err:
            _log.error(
                "reply.release_enqueue_failed",
                draft_id=str(draft_id),
                error_type=type(err).__name__,
            )
            return False
        return True

    @router.post("/tickets/{ticket_id}/drafts/{draft_id}/release", **docs("drafts_release"))
    async def release(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        draft_id: DraftId,
        body: m.ReleaseBody,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        try:
            async with session_factory() as session, session.begin():
                released = await decide(
                    session,
                    user,
                    ticket_id,
                    draft_id,
                    "release",
                    body.comment,
                    wall_now=wall_clock,
                    reply_text=body.reply_text,
                    confirmed=body.confirmed_amounts,
                    own_domains=domains,
                )
        except ApiError as err:
            return err.response()
        return m.ReleaseResult(
            draft_id=released, status="released", send_enqueued=await enqueue(released)
        )

    @router.post("/tickets/{ticket_id}/drafts/{draft_id}/discard", **docs("drafts_discard"))
    async def discard(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        draft_id: DraftId,
        body: m.ReplyDecisionBody,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        try:
            async with session_factory() as session, session.begin():
                await decide(
                    session, user, ticket_id, draft_id, "discard", body.comment, wall_now=wall_clock
                )
        except ApiError as err:
            return err.response()
        return m.DiscardResult(draft_id=draft_id, status="discarded")

    @router.get("/tickets/{ticket_id}/reply-target", **docs("reply_target"))
    async def target(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        async with session_factory() as session:
            ticket = await session.get(Ticket, ticket_id)
            if ticket is None:
                return ApiError(404, "not_found").response()
            found = await reply_target(session, ticket)
        if found is None:
            return m.ReplyTarget(message_id=None, to_addr=None)
        return m.ReplyTarget(message_id=found[0].id, to_addr=found[1])

    @router.post("/tickets/{ticket_id}/replies", **docs("replies_create"))
    async def own_reply(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        body: m.OwnReplyBody,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        try:
            async with session_factory() as session, session.begin():
                await store_own_reply(
                    session,
                    user,
                    ticket_id,
                    body.reply_id,
                    body.message_id,
                    body.reply_text,
                    body.confirmed_amounts,
                    own_domains=domains,
                    suggestion_id=body.suggestion_id,
                )
        except ApiError as err:
            return err.response()
        return m.ReleaseResult(
            draft_id=body.reply_id, status="released", send_enqueued=await enqueue(body.reply_id)
        )

    @router.post("/tickets/{ticket_id}/close", **docs("tickets_close"))
    async def close(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        body: m.CloseBody,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        try:
            async with session_factory() as session, session.begin():
                await close_ticket(
                    session,
                    user,
                    ticket_id,
                    body.reason,
                    body.text,
                    last_message_id=body.last_message_id,
                )
        except ApiError as err:
            return err.response()
        return m.CloseResult(ticket_id=ticket_id, status="closed")

    @router.post("/tickets/{ticket_id}/reply-check", **docs("reply_check"))
    async def check(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        body: m.ReplyCheckBody,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        try:
            async with session_factory() as session:
                context, findings = await _findings(session, user, ticket_id, body, domains)
                await session.rollback()
        except ApiError as err:
            return err.response()
        advice: list[dict[str, str]] | None = None  # no session is open during the model call
        if reply_guard is not None and all(f["effect"] != BLOCK for f in findings):
            advice = await advisory_findings(reply_guard, body.reply_text, context)
        if advice is None or any(f["check"] == GUARD_UNAVAILABLE for f in advice):
            return m.ReplyCheckResult(
                findings=[m.TextFinding(**f) for f in findings],
                model_check="not_checked",
                model_findings=[],
            )
        return m.ReplyCheckResult(
            findings=[m.TextFinding(**f) for f in findings],
            model_check="checked",
            model_findings=[m.Finding.model_validate(f) for f in advice],
        )

    return router


async def _findings(
    session: AsyncSession,
    user: AuthenticatedUser,
    ticket_id: UUID,
    body: m.ReplyCheckBody,
    own_domains: frozenset[str],
) -> tuple[TextContext, list[Finding]]:
    """(what the text is checked against, what the request that sends the text would find now)."""
    if body.approval_id is not None and body.draft_id is not None:
        raise ApiError(422, "validation_error")
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None:
        raise ApiError(404, "not_found")
    if body.approval_id is not None:
        found = await approval_text_findings(
            session, ticket_id, body.approval_id, body.reply_text, own_domains
        )
        if found is None:
            raise ApiError(404, "not_found")
        return found
    if body.draft_id is None:
        _, context = await own_reply_context(session, user, ticket, body.reply_text)
        return context, check_text(
            context, body.reply_text, roles=user.roles, own_domains=own_domains
        )
    draft = await session.get(ReplyDraft, body.draft_id)
    if draft is None or draft.ticket_id != ticket_id:
        raise ApiError(404, "not_found")
    message = await session.get_one(Message, draft.message_id)
    context = await text_context(
        session, ticket_id, message.id, recipient=reply_recipient(ticket, message)
    )
    return context, check_text(context, body.reply_text, roles=user.roles, own_domains=own_domains)


__all__ = ["ReleaseEnqueuer", "build_router", "decide"]
