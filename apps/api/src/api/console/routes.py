"""Read operations of the console on tickets (M7.B5): the list with its queues, one ticket, its
audit trail. Every signed-in role reads them; `api.auth` has authenticated the request before
routing. Nothing is written, and each answer is read from one snapshot of the database.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.approvals.errors import ApiError
from api.auth import AuthenticatedUser, authenticated_user
from api.console import images, tickets
from api.console import models as m
from api.console.operations import docs
from common.storage import ObjectStore

TicketId = Annotated[UUID, Path()]
Cursor = Annotated[str | None, Query(description="`next_cursor` of the page before; opaque.")]
MAX_ID = 2**63 - 1


def _position(cursor: str | None) -> int | None:
    """The last position of the page before (of a ticket, or the id of an event)."""
    if cursor is None:
        return None
    if re.fullmatch(r"[0-9]{1,19}", cursor) is None or int(cursor) > MAX_ID:
        raise ApiError(422, "validation_error")
    return int(cursor)


def build_router(
    *,
    session_factory: Callable[[], AsyncSession],
    object_store: ObjectStore,
    clock: Callable[[], datetime],
    wall_clock: Callable[[], datetime],
    trace_url: str | None = None,
    buyer_names: Mapping[str, str] | None = None,
) -> APIRouter:
    """`wall_clock`: the clock of the reply rate window; it differs from `clock` only when the
    API runs on a fixed one. `buyer_names`: company by buyer id, as far as this process knows
    them; the page shows the id of any other."""
    router = APIRouter(prefix="/v1")

    async def snapshot(session: AsyncSession) -> None:
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})

    @router.get("/tickets", **docs("tickets_list"))
    async def ticket_list(  # pyright: ignore[reportUnusedFunction]
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
        queue: Annotated[
            m.TicketQueue | None, Query(description="Defined in rest-api.md; absent: all tickets.")
        ] = None,
        status: m.TicketStatusName | None = None,
        reason: Annotated[str | None, Query(description="Equals `status_reason`.")] = None,
        flag: Annotated[str | None, Query(description="One of `flags`.")] = None,
        cursor: Cursor = None,
    ) -> Any:
        try:
            before = _position(cursor)
            if "\x00" in (reason or "") + (flag or ""):  # the database cannot hold it
                raise ApiError(422, "validation_error")
        except ApiError as err:
            return err.response()
        async with session_factory() as session:
            return await tickets.ticket_list(
                session,
                now=clock(),
                user_id=user.user_id,
                queue=queue,
                status=status,
                reason=reason,
                flag=flag,
                before=before,
            )

    @router.get("/tickets/{ticket_id}", **docs("tickets_detail"))
    async def ticket(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        async with session_factory() as session:
            await snapshot(session)
            found = await tickets.ticket_detail(
                session,
                ticket_id,
                roles=user.roles,
                now=clock(),
                wall_now=wall_clock,
                buyer_names=buyer_names or {},
            )
        return found or ApiError(404, "not_found").response()

    @router.get("/tickets/{ticket_id}/events", **docs("tickets_events"))
    async def events(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        _user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
        cursor: Cursor = None,
    ) -> Any:
        try:
            after = _position(cursor)
        except ApiError as err:
            return err.response()
        async with session_factory() as session:
            await snapshot(session)
            found = await tickets.ticket_events(
                session, ticket_id, after=after or 0, trace_url=trace_url
            )
        return found or ApiError(404, "not_found").response()

    @router.get("/tickets/{ticket_id}/attachments/{attachment_id}/image", **docs("tickets_image"))
    async def image(  # pyright: ignore[reportUnusedFunction]
        ticket_id: TicketId,
        attachment_id: Annotated[UUID, Path()],
        _user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        async with session_factory() as session:
            key = await images.stored_key(session, ticket_id, attachment_id)
        found = key and await images.image_response(object_store, key, attachment_id=attachment_id)
        return found or ApiError(404, "not_found").response()

    return router


__all__ = ["build_router"]
