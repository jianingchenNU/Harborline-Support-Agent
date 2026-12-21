"""The single outbound-mail port (changelog v1.1.5, owner item F).

Every email that leaves the system goes through `OutboundMail.send`. M6.3 adds the one real
adapter, `agent.outbound_smtp.SmtpOutboundMail` (stdlib SMTP; dev: Mailpit), next to this
module; the worker uses it when SMTP_HOST is set and `RefusingOutboundMail` otherwise. No other
module may import a mail sender (tests/unit/agent/test_outbound_port.py scans for it).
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
    # M6.3: the References header (the parent's References + its Message-ID); empty → the
    # adapter writes the In-Reply-To there
    references: tuple[str, ...] = ()
    ticket_id: UUID


class OutboundMail(Protocol):
    async def send(self, email: OutboundEmail) -> str:
        """Send one email and return its Message-ID."""
        ...


class OutboundDisabled(HarborlineError):
    """Sending was attempted while no outbound adapter is configured."""


class OutboundFailed(HarborlineError):
    """The mail server refused the message, dropped the connection or did not answer in time.
    `details` carry {ticket_id, cause: <exception class name>}, never the body or an address."""


class RefusingOutboundMail:
    """The adapter when no SMTP host is configured: refuses loudly, never drops a mail."""

    async def send(self, email: OutboundEmail) -> str:
        raise OutboundDisabled(
            "outbound mail is not enabled (SMTP_HOST is not set)",
            details={"ticket_id": str(email.ticket_id)},
        )


__all__ = [
    "OutboundDisabled",
    "OutboundEmail",
    "OutboundFailed",
    "OutboundMail",
    "RefusingOutboundMail",
]
