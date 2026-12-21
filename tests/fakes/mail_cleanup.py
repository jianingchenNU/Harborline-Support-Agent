"""M6.3: a committed run now sends mail, and the reply rate limit reads committed rows.

Tests that commit (the worlds with their own connections) remove the outbound rows of their OWN
tickets when they close, so neither the rate limit (3 replies per recipient per 24 hours) nor the
unique Message-ID can leak from one test into the next. Never a global delete.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


async def forget_mail(owner: AsyncEngine, ticket_ids: Iterable[Any]) -> None:
    ids = {uuid.UUID(str(t)) for t in ticket_ids}
    if not ids:
        return
    async with owner.begin() as c:
        for tid in ids:
            await c.execute(
                text("DELETE FROM app.outbound_messages WHERE ticket_id = :t"), {"t": tid}
            )
            await c.execute(
                text("DELETE FROM app.messages WHERE ticket_id = :t AND direction = 'outbound'"),
                {"t": tid},
            )
