"""The live demo in the console (M8.1; rest-api.md "Live demo"): what it has cost today, and "Write
as a buyer". Both exist only in `make demo-live` (`Settings.live_demo`); the API itself has no model
key and makes no model call.

A mail written here takes the way of every mail: the same parser, storage, threading and queue.
It is built from the buyer's registered address and marked as passed by our mail server, as the
mails of `make demo` are. Its text is untrusted.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.llm.ledger import LIVE_DAY_MICRO_USD, day_total
from api.approvals.errors import ApiError
from api.auth import AuthenticatedUser, authenticated_user
from api.console import models as m
from api.console.operations import docs
from api.inbound import SessionFactory, store_mail
from common.logging import get_logger
from common.money import Money
from common.storage import ObjectStore
from common.tickets.models import Message, Ticket
from common.time import utcnow

MICRO_PER_CENT = 10_000
# The most one call to the larger model can reserve: 20,000 input and 2,048 output tokens
ONE_CALL_MICRO_USD = 60_480
MAX_TICKETS = 10
SUPPORT_ADDRESS = "support@harborline.example"

_log = get_logger(__name__)


@dataclass(frozen=True)
class Buyer:
    buyer_id: str
    name: str
    contact: str
    email: str
    orders: tuple[tuple[str, str], ...]


# The four buyers whose shipments are in the demo database, as seeded
BUYERS: tuple[Buyer, ...] = (
    Buyer(
        "B-17873",
        "Fisher LLC",
        "Kayleigh Smith",
        "kayleigh.smith@fisher-llc.example",
        (("FI-1007", "delivered 2 days ago, can be claimed"), ("FI-1006", "delivered")),
    ),
    Buyer(
        "B-12931",
        "Robinson and Sons",
        "Rita Porter",
        "rita.porter@robinson-and-sons.example",
        (("RO-1014", "in production"), ("RO-1013", "shipped"), ("RO-1012", "delivered")),
    ),
    Buyer(
        "B-16923",
        "Jones and Sons",
        "Kenneth Williams",
        "kenneth.williams@jones-and-sons.example",
        (("JO-1014", "in production"), ("JO-1013", "ready to ship"), ("JO-1012", "shipped")),
    ),
    Buyer(
        "B-16353",
        "Powell, Wright and Smith",
        "Wendy Morris",
        "wendy.morris@powell-wright-and-smith.example",
        (("PO-1012", "in production"), ("PO-1011", "shipped"), ("PO-1010", "shipped")),
    ),
)


class InboundEnqueuer(Protocol):
    async def enqueue_inbound(self, message_id: UUID) -> None: ...


def live_status(ledger: Path | None, now: datetime) -> m.LiveMode:
    """`now`: the real clock, on which the day of the limit runs."""
    if ledger is None:
        return m.LiveMode(on=False, spent=None, limit=None, used_up=False, resets_at=None)
    tomorrow = datetime.combine(now.astimezone(UTC).date() + timedelta(days=1), time(), UTC)
    try:
        spent = day_total(ledger, now)
    except (OSError, ValueError) as err:
        _log.error("live.ledger_unreadable", error_type=type(err).__name__)
        spent = None
    return m.LiveMode(
        on=True,
        spent=None if spent is None else _usd(spent),
        limit=_usd(LIVE_DAY_MICRO_USD),
        used_up=spent is None or spent + ONE_CALL_MICRO_USD > LIVE_DAY_MICRO_USD,
        resets_at=tomorrow,
    )


def _usd(micro: int) -> Money:
    return Money(amount_minor=(micro + MICRO_PER_CENT // 2) // MICRO_PER_CENT, currency="USD")


def _photo(encoded: str) -> tuple[bytes, str]:
    """(the file, "png" or "jpeg"), or 422."""
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ApiError(422, "validation_error") from None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "png"
    if data.startswith(b"\xff\xd8\xff"):
        return data, "jpeg"
    raise ApiError(422, "validation_error")


def build_mail(
    buyer: Buyer, body: m.LiveMailBody, *, in_reply_to: str | None, now: datetime
) -> bytes:
    domain = buyer.email.partition("@")[2]
    mail = EmailMessage()
    mail["Message-ID"] = f"<live-{uuid4()}@{domain}>"
    mail["Date"] = format_datetime(now)
    mail["From"] = f"{buyer.contact} <{buyer.email}>"
    mail["To"] = SUPPORT_ADDRESS
    mail["Subject"] = body.subject
    if in_reply_to is not None:
        mail["In-Reply-To"] = in_reply_to
        mail["References"] = in_reply_to
    mail["Authentication-Results"] = (
        f"mx.harborline.example; spf=pass smtp.mailfrom={domain}; dkim=pass header.d={domain}"
    )
    mail.set_content(body.text)
    if body.photo is not None:
        data, kind = _photo(body.photo)
        mail.add_attachment(data, maintype="image", subtype=kind, filename=f"photo.{kind}")
    return mail.as_bytes()


async def _tickets(session: AsyncSession, buyer: Buyer) -> list[m.LiveTicket]:
    written = select(Message.ticket_id).where(
        Message.direction == "inbound", Message.from_addr == buyer.email
    )
    first = (
        select(Message.subject)
        .where(Message.ticket_id == Ticket.id, Message.direction == "inbound")
        .order_by(Message.received_at)
        .limit(1)
        .scalar_subquery()
    )
    rows = await session.execute(
        select(Ticket.id, Ticket.ticket_no, first)
        .where(Ticket.id.in_(written), Ticket.status != "closed")
        .order_by(Ticket.ticket_no.desc())
        .limit(MAX_TICKETS)
    )
    return [m.LiveTicket(ticket_id=i, ticket_no=n, subject=s) for i, n, s in rows]


async def _answered(session: AsyncSession, buyer: Buyer, ticket_id: UUID) -> str:
    """The Message-ID of the buyer's newest mail on the ticket; 404 when there is none."""
    found = await session.scalar(
        select(Message.message_id)
        .where(
            Message.ticket_id == ticket_id,
            Message.direction == "inbound",
            Message.from_addr == buyer.email,
        )
        .order_by(Message.received_at.desc())
        .limit(1)
    )
    if found is None:
        raise ApiError(404, "not_found")
    return found


def build_router(
    *,
    session_factory: SessionFactory,
    object_store: ObjectStore,
    enqueuer: InboundEnqueuer,
    clock: Callable[[], datetime],
    ledger: Path | None,
    real_clock: Callable[[], datetime] = utcnow,
) -> APIRouter:
    """`ledger`: the cost file of the live demo; None without live mode."""
    router = APIRouter(prefix="/v1/live")

    @router.get("", **docs("live_status"))
    async def status(  # pyright: ignore[reportUnusedFunction]
        _user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        return live_status(ledger, real_clock())

    @router.get("/buyers", **docs("live_buyers"))
    async def buyers(  # pyright: ignore[reportUnusedFunction]
        _user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        if ledger is None:
            return ApiError(404, "not_found").response()
        async with session_factory() as session:
            return m.LiveBuyerList(
                items=[
                    m.LiveBuyer(
                        buyer_id=b.buyer_id,
                        name=b.name,
                        contact=b.contact,
                        email=b.email,
                        orders=[m.LiveOrder(po_no=p, state=s) for p, s in b.orders],
                        tickets=await _tickets(session, b),
                    )
                    for b in BUYERS
                ]
            )

    @router.post("/mails", **docs("live_mails_create"))
    async def write(  # pyright: ignore[reportUnusedFunction]
        body: m.LiveMailBody,
        _user: AuthenticatedUser = Depends(authenticated_user),  # noqa: B008
    ) -> Any:
        buyer = next((b for b in BUYERS if b.buyer_id == body.buyer_id), None)
        if ledger is None or buyer is None:
            return ApiError(404, "not_found").response()
        now = clock()
        try:
            in_reply_to = None
            if body.ticket_id is not None:
                async with session_factory() as session:
                    in_reply_to = await _answered(session, buyer, body.ticket_id)
            raw = build_mail(buyer, body, in_reply_to=in_reply_to, now=now)
        except ApiError as err:
            return err.response()
        stored = await store_mail(
            raw, session_factory=session_factory, object_store=object_store, now=now
        )
        await enqueuer.enqueue_inbound(stored.message_id)
        return m.LiveMailResult(ticket_id=stored.ticket_id, ticket_no=stored.ticket_no)

    return router


__all__ = ["BUYERS", "build_mail", "build_router", "live_status"]
