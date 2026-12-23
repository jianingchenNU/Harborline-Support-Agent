"""Release and discard of a held reply (M7.B6; rest-api.md "Errors", "Repeating a decision",
"Held reply"). The API records a person's decision; it never sends and never claims a mail. The
job `worker.release.release_reply` checks everything again and sends, at most once.

One transaction per decision, under the ticket row's lock and then the recipient's advisory lock
(the order of `agent.nodes.send_reply`). The checks, in this order: role 403; the draft belongs to
the ticket 404; a decision that stands (the same one: the same 200, nothing written; the other one:
`already_decided`); newest draft `stale_draft`; then the one rule of the ticket page, the API and
the worker, `agent.release_policy.release_check` through `api.console.held.load_held`.

A decision stands until the worker holds the released reply again (`draft.held` with a later time);
a discard stands for good. The code writes both times under the ticket lock and only forward: a
decision is later than the hold it decides, whatever the clock says.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, Path
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from agent.held_reply import newest_draft_id, reply_recipient
from agent.nodes.send_reply import lock_recipient
from api.approvals.errors import ApiError
from api.auth import AuthenticatedUser, authenticated_user
from api.console import models as m
from api.console.held import Held, load_held
from api.console.operations import RELEASERS, docs
from common.approvals.models import (
    DRAFT_DISCARDED,
    DRAFT_RELEASED,
    ReplyDecision,
    ReplyDraft,
)
from common.logging import get_logger
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket
from common.time import utcnow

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
) -> None:
    """Record the decision, or raise `ApiError`; returns also when the same decision stands.
    `wall_now`: the clock of the reply rate window."""
    if user.roles.isdisjoint(RELEASERS):
        raise ApiError(403, "role_not_permitted")
    ticket = await session.get(Ticket, ticket_id, with_for_update=True, populate_existing=True)
    message_id = await session.scalar(
        select(ReplyDraft.message_id).where(
            ReplyDraft.id == draft_id, ReplyDraft.ticket_id == ticket_id
        )
    )
    if ticket is None or message_id is None:
        raise ApiError(404, "not_found")
    to_addr = reply_recipient(ticket, await session.get_one(Message, message_id))
    if to_addr is not None:
        await lock_recipient(session, to_addr)

    standing: Decision | None = await session.scalar(_STANDING, {"d": draft_id})
    if standing == decision:
        return
    if standing is not None:
        raise ApiError(409, "already_decided", {"status": STATUS[standing]})
    if await newest_draft_id(session, ticket_id) != draft_id:
        raise ApiError(409, "stale_draft")
    held = await load_held(session, ticket, wall_now=wall_now)
    if held is None or held.draft_id != draft_id:
        raise ApiError(409, "not_held")
    _check(held, decision)

    session.add(
        ReplyDecision(
            draft_id=draft_id,
            ticket_id=ticket_id,
            user_id=user.user_id,
            pat_id=user.pat_id,
            decision=decision,
            hold_reason=held.reason,
            comment=comment,
            at=max(utcnow(), held.held_at + timedelta(microseconds=1)),
        )
    )
    await session.execute(
        update(ReplyDraft).where(ReplyDraft.id == draft_id).values(status=STATUS[decision])
    )
    await append_event(
        session,
        ticket_id=ticket_id,
        type=EVENT[decision],
        actor=f"user:{user.user_id}",
        payload={"draft_id": str(draft_id), "reason": held.reason},
    )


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
) -> APIRouter:
    router = APIRouter(prefix="/v1")

    async def run(
        user: AuthenticatedUser,
        ticket_id: UUID,
        draft_id: UUID,
        decision: Decision,
        body: m.ReplyDecisionBody,
    ) -> ApiError | None:
        try:
            async with session_factory() as session, session.begin():
                await decide(
                    session, user, ticket_id, draft_id, decision, body.comment, wall_now=wall_clock
                )
        except ApiError as err:
            return err
        return None

    @router.post("/tickets/{ticket_id}/drafts/{draft_id}/release", **docs("drafts_release"))
    async def release(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        draft_id: DraftId,
        body: m.ReplyDecisionBody,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        refused = await run(user, ticket_id, draft_id, "release", body)
        if refused is not None:
            return refused.response()
        try:  # after the commit; a repeated release queues again ("Release again")
            await enqueuer.enqueue_release(draft_id)
            enqueued = True
        except Exception as err:
            enqueued = False
            _log.error(
                "reply.release_enqueue_failed",
                draft_id=str(draft_id),
                error_type=type(err).__name__,
            )
        return m.ReleaseResult(draft_id=draft_id, status="released", send_enqueued=enqueued)

    @router.post("/tickets/{ticket_id}/drafts/{draft_id}/discard", **docs("drafts_discard"))
    async def discard(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        draft_id: DraftId,
        body: m.ReplyDecisionBody,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        refused = await run(user, ticket_id, draft_id, "discard", body)
        if refused is not None:
            return refused.response()
        return m.DiscardResult(draft_id=draft_id, status="discarded")

    return router


__all__ = ["ReleaseEnqueuer", "build_router", "decide"]
