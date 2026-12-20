"""Photo evidence of a ticket, counted by code from stored attachments (M5.2b).

`evidence_photos_count` of the claims_refunds facts is never model text (constitution II,
changelog v1.1.15). The worker counts the distinct sha256 of the ticket's damage photos with
exactly the filter of the view `app.ticket_photo_evidence` (contracts/mcp-tools.md "Photo
evidence view", app migration 0003), which commerce-mcp reads for its own check: an image
(`lower(mime) LIKE 'image/%'`), not quarantined, whose vision category is exactly `damage`, on an
inbound message whose own sender was verified for the ticket's buyer, the ticket's buyer being
`buyer_id` (the acting buyer). The worker reads the tables (its role owns no grant on the view);
the filter is the same, so both sides count the same photos.

The caller reads in a short transaction of its own, closed before any model or tool call: no
lock is held across them.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.tickets.models import Attachment, Message, Ticket

DAMAGE_CATEGORY = "damage"


async def count_damage_photos(
    session: AsyncSession, *, ticket_id: UUID | str, buyer_id: str | None
) -> int:
    """Distinct sha256 of the ticket's damage photos (0 for an unknown ticket, a ticket of
    another buyer, an empty buyer id or a ticket id that is not a UUID)."""
    if not buyer_id:
        return 0
    try:
        ticket_uuid = ticket_id if isinstance(ticket_id, UUID) else UUID(str(ticket_id))
    except ValueError:
        return 0
    statement = (
        select(func.count(func.distinct(Attachment.sha256)))
        .select_from(Attachment)
        .join(Message, Message.id == Attachment.message_id)
        .join(Ticket, Ticket.id == Message.ticket_id)
        .where(
            Ticket.id == ticket_uuid,
            Ticket.buyer_id.is_not(None),
            Ticket.buyer_id == buyer_id,
            Message.direction == "inbound",
            Message.sender_verified.is_(True),
            Message.buyer_id == Ticket.buyer_id,
            Attachment.quarantined.is_(False),
            func.lower(Attachment.mime).like("image/%"),
            Attachment.vision_summary["category"].astext == DAMAGE_CATEGORY,
        )
    )
    count = (await session.execute(statement)).scalar_one()
    return int(count or 0)


__all__ = ["DAMAGE_CATEGORY", "count_damage_photos"]
