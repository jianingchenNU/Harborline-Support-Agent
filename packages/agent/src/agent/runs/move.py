"""Move a message whose ticket was closed after the webhook stored it (M5.1c).

Owner note 1 (M5.1, ruling 2026-12-17 at the M3 merge): "no inbound buyer message may end
without an effect on a ticket or a flag a human can see; this covers the reply that arrives
while its ticket is being closed".

Owner note 3 (M5.1/M7, M3 gate round 4), approved plan: "Move such a message to a new linked
ticket in the worker, as the webhook does for closed tickets". The webhook routes a message to a
new linked ticket when its target is closed or resolved more than 14 days ago; a ticket can get
there AFTER the webhook stored the message (the worker closed a ticket created by automatic mail
that the buyer replied onto while it was `new`; a human closes it, M7; the 14-day window runs
out while the message waits). The worker job then moves the message, with the webhook's own
functions (`common.tickets.service.routes_to_new_ticket`, `open_linked_ticket`), before the run
starts:
- old ticket: one `message.moved` event (`message_id`, `to_ticket_id`; actor `system`), nothing
  else changes;
- new ticket: `ticket.created`, `ticket.linked`, then the message's `message.received` (so the
  message is the creating message of the new ticket, `agent.deps.message_created_ticket`);
- the message row moves (`messages.ticket_id`); the run continues on the new ticket with its
  own lease and its own LangGraph thread (thread = new ticket id).

Not moved: automatic mail (FR-INT-04 headers; it gets `message.auto_ignored` from
`close_silently` on the ticket it was stored on), a processed message, and a message whose run
already recorded a node effect on its ticket (a run interrupted after its first effect resumes
where it stopped; the move happens only before the first effect).

The move is ONE short fenced transaction under the old ticket's lease
(`agent.runs.effects.fenced_transaction`): the message and ticket rows are locked and re-read
inside it, so it is atomic, and a redelivered job finds the message on the new ticket (which is
`new`) and moves nothing again. No model or tool is called here.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy import select

from agent.runs.effects import fenced_transaction
from agent.runs.lease import Lease, SessionFactory
from common.mailheaders import is_auto_reply
from common.tickets.events import append_event
from common.tickets.models import GraphNodeEffect, Message, Ticket, TicketEvent
from common.tickets.service import open_linked_ticket, routes_to_new_ticket

ACTOR = "system"
MESSAGE_MOVED = "message.moved"
MESSAGE_RECEIVED = "message.received"
THREADED_BY_UNKNOWN = "none"


async def move_if_routed(
    session_factory: SessionFactory, lease: Lease, *, clock: Callable[[], datetime]
) -> UUID | None:
    """Move `lease.message_id` to a new linked ticket when its ticket (`lease.ticket_id`) now
    routes to a new ticket; returns the new ticket's id, or None when nothing moved.

    Raises `LeaseLost` (nothing written) when the lease no longer holds.
    """
    async with fenced_transaction(session_factory, lease, clock=clock) as session:
        message = await session.get(Message, lease.message_id, with_for_update=True)
        if (
            message is None
            or message.processed_at is not None
            or message.ticket_id != lease.ticket_id
            or is_auto_reply(message.headers)
        ):
            return None
        ticket = await session.get(Ticket, lease.ticket_id, with_for_update=True)
        now = clock()
        if ticket is None or not routes_to_new_ticket(ticket, now):
            return None
        started = await session.execute(
            select(GraphNodeEffect.node).where(GraphNodeEffect.message_id == message.id).limit(1)
        )
        if started.first() is not None:
            return None
        received = (
            await session.execute(
                select(TicketEvent.payload)
                .where(
                    TicketEvent.ticket_id == ticket.id,
                    TicketEvent.type == MESSAGE_RECEIVED,
                    TicketEvent.payload["message_id"].astext == str(message.id),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        threaded_by = (received or {}).get("threaded_by", THREADED_BY_UNKNOWN)

        new = await open_linked_ticket(session, ticket, now)
        message.ticket_id = new.id
        await session.flush()
        await append_event(
            session,
            ticket_id=new.id,
            type=MESSAGE_RECEIVED,
            actor=ACTOR,
            payload={
                "message_id": str(message.id),
                "rfc_message_id": message.message_id,
                "raw_sha256": message.raw_sha256,
                "threaded_by": threaded_by,
            },
        )
        await append_event(
            session,
            ticket_id=ticket.id,
            type=MESSAGE_MOVED,
            actor=ACTOR,
            payload={"message_id": str(message.id), "to_ticket_id": str(new.id)},
        )
        return new.id


__all__ = ["MESSAGE_MOVED", "move_if_routed"]
