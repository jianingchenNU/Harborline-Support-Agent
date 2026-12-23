"""The SMTP adapter behind `OutboundMail` (M6.3; dev: Mailpit, compose `mailpit:1025`).

Stdlib `smtplib` run in `asyncio.to_thread`, so the event loop is never blocked by a slow mail
server. One message per call: headers From, To, Subject, Message-ID (`<hex@domain of the From
address>`, returned by `send`), Date, In-Reply-To and References (`references` joined by a space,
else the In-Reply-To), a text/plain UTF-8 body. The envelope recipient is `email.to` only (a
header never adds one). A CR or LF in any header value or address refuses the mail before a
connection is opened (a line break never makes a header). A refusal, a dropped connection or a
timeout raises `OutboundFailed` with {ticket_id, cause: <exception class name>}: never the body or
an address. No credentials (Mailpit needs none); no retry here (the graph never retries a send).
"""

from __future__ import annotations

import asyncio
import smtplib
import uuid
from email.message import EmailMessage
from email.utils import formatdate

from agent.outbound import OutboundEmail, OutboundFailed

DEFAULT_TIMEOUT = 10.0
_LINE_BREAKS = ("\r", "\n")


class SmtpOutboundMail:
    """`OutboundMail` over SMTP (no TLS, no auth: the dev relay is Mailpit on the compose net)."""

    def __init__(
        self, host: str, port: int, from_addr: str, *, timeout: float = DEFAULT_TIMEOUT
    ) -> None:
        self._host = host
        self._port = port
        self._from = from_addr
        self._timeout = timeout
        self._domain = from_addr.rsplit("@", 1)[-1] if "@" in from_addr else "localhost"

    async def send(self, email: OutboundEmail) -> str:
        message_id = f"<{uuid.uuid4().hex}@{self._domain}>"
        try:
            message = self._build(email, message_id)
            await asyncio.to_thread(self._deliver, message, email.to)
        except Exception as err:
            raise OutboundFailed(
                "the mail could not be sent",
                details={"ticket_id": str(email.ticket_id), "cause": type(err).__name__},
            ) from None
        return message_id

    def _build(self, email: OutboundEmail, message_id: str) -> EmailMessage:
        references = " ".join(email.references) if email.references else email.in_reply_to
        values = [email.to, email.subject, self._from, email.in_reply_to or "", references or ""]
        if any(ch in value for value in values for ch in _LINE_BREAKS):
            raise ValueError("a line break in a header value")
        message = EmailMessage()
        message["From"] = self._from
        message["To"] = email.to
        message["Subject"] = email.subject
        message["Message-ID"] = message_id
        message["Date"] = formatdate(usegmt=True)
        if email.in_reply_to:
            message["In-Reply-To"] = email.in_reply_to
        if references:
            message["References"] = references
        message.set_content(email.body_text, subtype="plain", charset="utf-8")
        return message

    def _deliver(self, message: EmailMessage, to: str) -> None:
        with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as client:
            client.send_message(message, from_addr=self._from, to_addrs=[to])


__all__ = ["DEFAULT_TIMEOUT", "SmtpOutboundMail"]
