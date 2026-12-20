"""The worker's reads and writes of the approval tables (m5b-plan §2.3, §2.4, §2.6; M5.4c).

The worker role `app_worker` inserts an approval request with its own columns only (the API
owns `status`, `revision`, `approved_actions`, `decided_at`, `requested_by_user_id`), writes the
terminal facts of an approved request as an INSERT into `approval_request_closures` (consumed,
voided, expired; never an UPDATE of the API's status) and reads a minted token only through the
filtered view `approval_tokens_ready` (approved, unexpired, unclosed). A token is returned to
the caller as a local value and never logged, stored, put into a state or an exception.

Effective status = the closure's status when there is one, else the API's status (view
`approval_status`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common.approvals.models import ApprovalRequest, ApprovalRequestClosure

AWAITING = "awaiting_approval"
APPROVED = "approved"
REJECTED = "rejected"
TAKEN_OVER = "taken_over"
DECIDED: frozenset[str] = frozenset({APPROVED, REJECTED, TAKEN_OVER})
CONSUMED, VOIDED, EXPIRED = "consumed", "voided", "expired"
CLOSED: frozenset[str] = frozenset({CONSUMED, VOIDED, EXPIRED})
# A request that still holds the message (and its entity): waiting for a decision, or approved
# and not yet closed by the worker.
PENDING: frozenset[str] = frozenset({AWAITING, APPROVED})

_EFFECTIVE = text(
    "SELECT id, ticket_id, message_id, round, status FROM app.approval_status WHERE id = :i"
)


@dataclass(frozen=True)
class RequestRef:
    id: UUID
    ticket_id: UUID
    message_id: UUID
    round: int
    status: str  # effective status


async def effective(session: AsyncSession, approval_id: UUID) -> RequestRef | None:
    row = (await session.execute(_EFFECTIVE, {"i": approval_id})).one_or_none()
    if row is None:
        return None
    return RequestRef(row[0], row[1], row[2], int(row[3]), str(row[4]))


async def read_effective(
    factory: async_sessionmaker[AsyncSession], approval_id: UUID
) -> RequestRef | None:
    """`effective` in a short read transaction of its own."""
    async with factory() as session:
        ref = await effective(session, approval_id)
        await session.rollback()
    return ref


async def latest_of_message(session: AsyncSession, message_id: UUID) -> RequestRef | None:
    """The request of the message's latest round (effective status), or None."""
    row = (
        await session.execute(
            text(
                "SELECT id, ticket_id, message_id, round, status FROM app.approval_status"
                " WHERE message_id = :m ORDER BY round DESC LIMIT 1"
            ),
            {"m": message_id},
        )
    ).one_or_none()
    if row is None:
        return None
    return RequestRef(row[0], row[1], row[2], int(row[3]), str(row[4]))


async def pending_of_ticket(session: AsyncSession, ticket_id: UUID) -> list[RequestRef]:
    """Every request of the ticket that is still pending (awaiting a decision, or approved and
    not closed)."""
    rows = await session.execute(
        text(
            "SELECT id, ticket_id, message_id, round, status FROM app.approval_status"
            " WHERE ticket_id = :t AND status IN ('awaiting_approval', 'approved')"
        ),
        {"t": ticket_id},
    )
    return [RequestRef(r[0], r[1], r[2], int(r[3]), str(r[4])) for r in rows]


async def other_pending(session: AsyncSession, ticket_id: UUID, message_id: UUID) -> bool:
    """Whether another message of the ticket has a pending request (m5b-plan §4.1 S12)."""
    return any(r.message_id != message_id for r in await pending_of_ticket(session, ticket_id))


def entity_of(action: Mapping[str, Any]) -> str | None:
    """The entity an action works on: the order (`so_no`) or the payload's contact."""
    so_no = action.get("so_no")
    if isinstance(so_no, str) and so_no:
        return so_no
    payload: object = action.get("payload")
    if isinstance(payload, Mapping):
        contact = cast(Mapping[str, Any], payload).get("contact_id")
        if isinstance(contact, str) and contact:
            return contact
    return None


async def pending_entities(
    session: AsyncSession, ticket_id: UUID, message_id: UUID
) -> set[tuple[str, str | None]]:
    """(action_type, entity) of every pending request of OTHER messages of the ticket (§4.2
    rule 4: no second approval for the same entity)."""
    others = [
        r.id for r in await pending_of_ticket(session, ticket_id) if r.message_id != message_id
    ]
    found: set[tuple[str, str | None]] = set()
    for approval_id in others:
        req = await session.get(ApprovalRequest, approval_id)
        if req is None:
            continue
        actions = req.approved_actions if req.approved_actions is not None else req.actions
        for action in cast(Sequence[Mapping[str, Any]], actions or []):
            found.add((str(action.get("action_type")), entity_of(action)))
    return found


async def load_request(session: AsyncSession, approval_id: UUID) -> ApprovalRequest | None:
    return await session.get(ApprovalRequest, approval_id)


async def close(session: AsyncSession, approval_id: UUID, status: str, reason: str) -> None:
    """The worker's terminal fact of an approved request (INSERT only; the DB trigger refuses
    a closure of a request that is not `approved` and a second closure)."""
    await session.execute(
        insert(ApprovalRequestClosure).values(approval_id=approval_id, status=status, reason=reason)
    )


async def is_closed(session: AsyncSession, approval_id: UUID) -> bool:
    row = await session.get(ApprovalRequestClosure, approval_id)
    return row is not None


async def read_token(
    factory: async_sessionmaker[AsyncSession], approval_id: UUID, action_index: int
) -> str | None:
    """The minted token of one action from `approval_tokens_ready` (None: none ready: expired,
    purged, closed or never minted). Short read; the caller keeps it in a local variable."""
    async with factory() as session:
        value = (
            await session.execute(
                text(
                    "SELECT token FROM app.approval_tokens_ready"
                    " WHERE approval_id = :i AND action_index = :n"
                ),
                {"i": approval_id, "n": action_index},
            )
        ).scalar_one_or_none()
        await session.rollback()
    return None if value is None else str(value)


async def given_role_keys(session: AsyncSession, approval_id: UUID, revision: int) -> set[str]:
    """The roles whose key is given on the request's revision (read only; the SLA cron's
    reassignment, m5b-plan §7.2). A replaced key still names its role."""
    rows = await session.execute(
        text(
            "SELECT DISTINCT role_key FROM app.approval_decisions WHERE approval_id = :i"
            " AND revision = :r AND role_key IS NOT NULL"
        ),
        {"i": approval_id, "r": revision},
    )
    return {str(r[0]) for r in rows}


async def parked_message_ids(session: AsyncSession, ticket_id: UUID) -> set[UUID]:
    """Messages of the ticket whose run is parked (a pending request of the message)."""
    return {r.message_id for r in await pending_of_ticket(session, ticket_id)}


async def new_request(session: AsyncSession, values: Mapping[str, Any]) -> None:
    """INSERT of a request with the worker's columns only (column-level INSERT, m5b-plan §2.3
    B2): the API's columns take their defaults."""
    await session.execute(insert(ApprovalRequest).values(**dict(values)))


async def request_exists(session: AsyncSession, approval_id: UUID) -> bool:
    found = (
        await session.execute(select(ApprovalRequest.id).where(ApprovalRequest.id == approval_id))
    ).scalar_one_or_none()
    return found is not None


__all__ = [
    "APPROVED",
    "AWAITING",
    "CLOSED",
    "CONSUMED",
    "DECIDED",
    "EXPIRED",
    "PENDING",
    "REJECTED",
    "TAKEN_OVER",
    "VOIDED",
    "RequestRef",
    "close",
    "effective",
    "entity_of",
    "given_role_keys",
    "is_closed",
    "latest_of_message",
    "load_request",
    "new_request",
    "other_pending",
    "parked_message_ids",
    "pending_entities",
    "pending_of_ticket",
    "read_effective",
    "read_token",
    "request_exists",
]
