"""Recording fake of the single outbound-mail port (`agent.outbound.OutboundMail`, M3.2).

In M3 nothing sends; scenarios assert `sent == []`. M6 sends through the same port.
"""

from __future__ import annotations

import uuid
from typing import Any


class RecordingOutboundMail:
    """Implements `OutboundMail.send(email) -> str`; keeps every email it was given."""

    def __init__(self) -> None:
        # list[agent.outbound.OutboundEmail]; Any so this module imports before `agent` exists.
        self.sent: list[Any] = []
        # a Message-ID is unique in the database; a committed run must not collide with another
        self._token = uuid.uuid4().hex[:12]

    async def send(self, email: Any) -> str:
        self.sent.append(email)
        return f"<recorded-{len(self.sent)}-{self._token}@harborline.example>"
