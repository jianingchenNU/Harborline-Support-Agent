""" "Check the sender again" (M8.9; rest-api.md): the person who has a ticket asks for a new check
of a mail whose sender was not verified. The worker makes it (`worker.sender`); the agent does not
start. The answer says whether a reply can be sent now, and if not, why."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, Path
from sqlalchemy.ext.asyncio import AsyncSession

from api.approvals.errors import ApiError
from api.auth import AuthenticatedUser, authenticated_user
from api.console import models as m
from api.console.operations import docs
from api.own_reply import reply_target, require_owner
from common.logging import get_logger
from common.tickets.models import Message, Ticket
from common.tickets.status import TicketStatus

TicketId = Annotated[UUID, Path()]
MessageId = Annotated[UUID, Path()]

_log = get_logger(__name__)


class SenderChecker(Protocol):
    async def check_sender(self, message_id: UUID, user_id: UUID) -> list[str] | None: ...


async def _may_check(
    session: AsyncSession, user: AuthenticatedUser, ticket_id: UUID, message_id: UUID
) -> None:
    ticket = await session.get(Ticket, ticket_id)
    message = await session.get(Message, message_id)
    if ticket is None:
        raise ApiError(404, "not_found")
    require_owner(ticket, user)
    if message is None or message.ticket_id != ticket_id or message.direction != "inbound":
        raise ApiError(404, "not_found")
    if ticket.status == TicketStatus.CLOSED.value:
        raise ApiError(409, "ticket_closed")


def build_router(
    *, session_factory: Callable[[], AsyncSession], checker: SenderChecker
) -> APIRouter:
    router = APIRouter(prefix="/v1")

    @router.post(
        "/tickets/{ticket_id}/messages/{message_id}/sender-check", **docs("sender_checks_create")
    )
    async def check(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        message_id: MessageId,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        try:
            async with session_factory() as session:
                await _may_check(session, user, ticket_id, message_id)
        except ApiError as err:
            return err.response()
        reasons: list[str] | None = None
        try:
            reasons = await checker.check_sender(message_id, user.user_id)
        except Exception as err:
            _log.error(
                "sender_check.failed", message_id=str(message_id), error_type=type(err).__name__
            )
        async with session_factory() as session:
            target = await reply_target(session, await session.get_one(Ticket, ticket_id))
        return m.SenderCheckResult(
            checked=reasons is not None, can_reply=target is not None, reasons=reasons or []
        )

    return router


__all__ = ["SenderChecker", "build_router"]
