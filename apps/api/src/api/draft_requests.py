"""A person who has a ticket asks for a draft (M8.0b; rest-api.md "Draft on request"). The API
stores the request and queues the worker's job `write_draft_suggestion`; the text goes to the
person, never to the buyer. What a person sends is an own reply (`api.own_reply`)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Annotated, Any, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, Path
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.approvals.errors import ApiError
from api.auth import AuthenticatedUser, authenticated_user
from api.console import models as m
from api.console.operations import docs
from api.own_reply import reply_target, require_owner
from common.approvals.models import DraftSuggestion
from common.logging import get_logger
from common.tickets.events import append_event
from common.tickets.models import Ticket
from common.tickets.status import TicketStatus
from common.time import utcnow

EVENT_REQUESTED = "draft.requested"
MAX_PER_TICKET = 10
LOST_AFTER = timedelta(minutes=2)  # still queued after this: its job was lost
QUEUED, FAILED = "queued", "failed"
TIMED_OUT, NOT_QUEUED = "timed_out", "not_queued"

TicketId = Annotated[UUID, Path()]
RequestId = Annotated[UUID, Path()]

_log = get_logger(__name__)


class SuggestionEnqueuer(Protocol):
    async def enqueue_suggestion(self, request_id: UUID) -> None: ...


def _end(row: DraftSuggestion, reason: str) -> None:
    row.status, row.reason, row.finished_at = FAILED, reason, utcnow()


def _end_if_lost(row: DraftSuggestion) -> None:
    if row.status == QUEUED and utcnow() - row.created_at > LOST_AFTER:
        _end(row, TIMED_OUT)


async def request_draft(
    session: AsyncSession, user: AuthenticatedUser, ticket_id: UUID, instruction: str
) -> DraftSuggestion:
    ticket = await session.get(Ticket, ticket_id, with_for_update=True)
    if ticket is None:
        raise ApiError(404, "not_found")
    require_owner(ticket, user)
    if ticket.status == TicketStatus.CLOSED.value:
        raise ApiError(409, "ticket_closed")
    target = await reply_target(session, ticket)
    if target is None:
        raise ApiError(409, "no_verified_address")
    waiting = await session.scalar(
        select(DraftSuggestion)
        .where(DraftSuggestion.ticket_id == ticket_id, DraftSuggestion.status == QUEUED)
        .with_for_update()
    )
    if waiting is not None:
        _end_if_lost(waiting)
        if waiting.status == QUEUED:
            raise ApiError(409, "draft_in_progress")
        await session.flush()  # one queued request per ticket
    asked = await session.scalar(
        select(func.count())
        .select_from(DraftSuggestion)
        .where(DraftSuggestion.ticket_id == ticket_id)
    )
    if (asked or 0) >= MAX_PER_TICKET:
        raise ApiError(409, "too_many_drafts")
    row = DraftSuggestion(
        ticket_id=ticket_id,
        message_id=target[0].id,
        requested_by=user.user_id,
        instruction=instruction.strip(),
        status=QUEUED,
        findings=[],
        created_at=utcnow(),
    )
    session.add(row)
    await session.flush()
    await append_event(
        session,
        ticket_id=ticket_id,
        type=EVENT_REQUESTED,
        actor=f"user:{user.user_id}",
        payload={"request_id": str(row.id), "message_id": str(row.message_id)},
    )
    return row


async def _read(
    session: AsyncSession, user: AuthenticatedUser, ticket_id: UUID, request_id: UUID
) -> DraftSuggestion:
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None:
        raise ApiError(404, "not_found")
    require_owner(ticket, user)
    row = await session.get(DraftSuggestion, request_id, with_for_update=True)
    if row is None or row.ticket_id != ticket_id:
        raise ApiError(404, "not_found")
    _end_if_lost(row)
    return row


def _answer(row: DraftSuggestion) -> m.DraftRequest:
    return m.DraftRequest.model_validate(
        {
            "id": row.id,
            "message_id": row.message_id,
            "status": row.status,
            "reason": row.reason,
            "language": row.language,
            "body_text": row.body_text,
            "findings": row.findings,
        }
    )


def build_router(
    *,
    session_factory: Callable[[], AsyncSession],
    enqueuer: SuggestionEnqueuer,
    public_demo: bool = False,
) -> APIRouter:
    router = APIRouter(prefix="/v1")

    @router.post("/tickets/{ticket_id}/draft-requests", **docs("draft_requests_create"))
    async def create(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        body: m.DraftRequestBody,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        if public_demo:  # an instruction has no recorded answer
            return ApiError(403, "not_in_public_demo").response()
        try:
            async with session_factory() as session, session.begin():
                row = await request_draft(session, user, ticket_id, body.instruction)
                answer = _answer(row)
        except ApiError as err:
            return err.response()
        try:
            await enqueuer.enqueue_suggestion(answer.id)
        except Exception as err:
            _log.error(
                "draft_request.enqueue_failed",
                request_id=str(answer.id),
                error_type=type(err).__name__,
            )
            async with session_factory() as session, session.begin():
                row = await session.get_one(DraftSuggestion, answer.id, with_for_update=True)
                if row.status == QUEUED:
                    _end(row, NOT_QUEUED)
                answer = _answer(row)
        return answer

    @router.get("/tickets/{ticket_id}/draft-requests/{request_id}", **docs("draft_requests_get"))
    async def read(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        request_id: RequestId,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        try:
            async with session_factory() as session, session.begin():
                return _answer(await _read(session, user, ticket_id, request_id))
        except ApiError as err:
            return err.response()

    return router


__all__ = ["LOST_AFTER", "MAX_PER_TICKET", "SuggestionEnqueuer", "build_router", "request_draft"]
