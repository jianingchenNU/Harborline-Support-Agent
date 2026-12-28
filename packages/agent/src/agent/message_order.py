"""The order of a ticket's messages (SQL): the held reply, the conversation and the pages use it."""

from __future__ import annotations

# The place of the message `m` among those of the same `received_at` (a fixed demo clock)
MESSAGE_SEQ = (
    "coalesce((SELECT max(e.id) FROM app.ticket_events e WHERE e.ticket_id = m.ticket_id"
    " AND ((e.type = 'message.received' AND e.payload ->> 'message_id' = m.id::text)"
    " OR (e.type = 'reply.sent' AND e.payload ->> 'message_id' = m.message_id))), 0)"
)

__all__ = ["MESSAGE_SEQ"]
