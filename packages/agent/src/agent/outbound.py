"""The single outbound-mail port (changelog v1.1.5, owner item F).

Every email that leaves the system goes through `OutboundMail.send`. In M3 nothing sends: the
worker is wired with `RefusingOutboundMail`. M6.3 adds the one real adapter (Mailpit/SMTP) in
this package, next to this module; no other module may import a mail sender
(tests/unit/agent/test_outbound_port.py scans for it).
"""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from common.errors import HarborlineError


class OutboundEmail(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    to: str
    subject: str
    body_text: str
    in_reply_to: str | None = None
    ticket_id: UUID


class OutboundMail(Protocol):
    async def send(self, email: OutboundEmail) -> str:
        """Send one email and return its Message-ID."""
        ...


class OutboundDisabled(HarborlineError):
    """Sending was attempted while no outbound adapter is configured."""


class RefusingOutboundMail:
    """Default adapter until M6.3: refuses loudly, never drops a mail silently."""

    async def send(self, email: OutboundEmail) -> str:
        raise OutboundDisabled(
            "outbound mail is not enabled (the send adapter arrives in M6.3)",
            details={"ticket_id": str(email.ticket_id)},
        )


__all__ = ["OutboundDisabled", "OutboundEmail", "OutboundMail", "RefusingOutboundMail"]
