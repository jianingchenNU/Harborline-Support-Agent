"""Inbound email webhook: `POST /v1/inbound/email/{provider}` (contracts/rest-api.md "Channels").

Flow: provider known (404) → cheap header checks (401) → body read with a size cap (413) →
signature (401) → headers parsed (400) → raw MIME to object storage under its sha256 → ONE
database transaction (dedupe on Message-ID, threading, events) → commit → enqueue → 200.
An enqueue failure answers 503 so the provider retries; a redelivery of a known Message-ID whose
message is not processed yet enqueues its job again (job id `inbound:<message row id>`).

The webhook never decides who the sender is: `sender_verified`, `contact_id` and `buyer_id` stay
unset here, also for a threaded reply (identify_sender, M3.3; changelog v1.1.5 item A). For the
same reason it never reopens a resolved ticket (owner ruling 2, 2026-12-17): a reply inside the
14-day window is appended with the status still `resolved`, and the worker reopens the ticket
only for a verified contact of the ticket's buyer. Routing to a new linked ticket (closed, or
resolved more than 14 days ago) stays here, through `common.tickets.service`
(`routes_to_new_ticket`, `open_linked_ticket`), the functions the worker uses for a message
whose ticket is closed after the webhook stored it (M5.1c).
Secrets, signatures and message bodies are never logged.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import hmac
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from arq.connections import ArqRedis, RedisSettings, create_pool
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.logging import get_logger
from common.storage import ObjectStore, raw_mime_key
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket
from common.tickets.service import open_linked_ticket, open_ticket, routes_to_new_ticket

TIMESTAMP_HEADER = "X-Harborline-Timestamp"
SIGNATURE_HEADER = "X-Harborline-Signature"
SIGNATURE_SCHEME = "v1"
REPLAY_WINDOW_SECONDS = 300
INBOUND_JOB = "process_inbound_message"
RESUME_JOB = "resume_approval"  # the worker job that resumes a parked graph (M5.4c)
RELEASE_JOB = "release_reply"  # the worker job that sends a released reply (M7.B6)
SUGGESTION_JOB = "write_draft_suggestion"  # the worker job of a requested draft (M8.0b)
SENDER_JOB = "check_sender_again"  # the worker job of "Check the sender again" (M8.9)
SENDER_WAIT_S = 15.0  # a lookup with its retries waits up to 7 s
GENERATED_ID_DOMAIN = "generated.harborline.example"
ACTOR = "system"

ThreadedBy = Literal["none", "in_reply_to", "references", "subject_token"]
SessionFactory = Callable[[], AsyncSession]
Clock = Callable[[], datetime]

_log = get_logger(__name__)
_TIMESTAMP = re.compile(r"[0-9]{1,12}")
_MSG_ID = re.compile(r"<[^<>\s]+>")
_SUBJECT_TOKEN = re.compile(r"\[HL-#([0-9]{1,18})\]")


# --- signature ----------------------------------------------------------------------------
def sign(secret: str, timestamp: str, body: bytes) -> str:
    """`v1=` + hex(HMAC-SHA256(secret, timestamp + "." + body))."""
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return f"{SIGNATURE_SCHEME}={mac.hexdigest()}"


class InboundEmailAdapter(Protocol):
    """One email provider's webhook format. A new provider is another implementation."""

    def precheck(self, headers: Mapping[str, str]) -> bool:
        """Cheap refusal before the body is read (missing headers, stale timestamp)."""
        ...

    def verify(self, headers: Mapping[str, str], body: bytes) -> bool:
        """True only for an authentic request inside the replay window."""
        ...

    def raw_mime(self, body: bytes) -> bytes:
        """The RFC 5322 message carried by a verified request body."""
        ...


class GenericAdapter:
    """Body = raw MIME; `X-Harborline-Timestamp` (unix seconds) and
    `X-Harborline-Signature: v1=<hex>` over `timestamp + "." + body`; ±300 s replay window."""

    def __init__(
        self, secret: str, clock: Clock, *, window_seconds: int = REPLAY_WINDOW_SECONDS
    ) -> None:
        self._secret = secret
        self._clock = clock
        self._window = window_seconds

    def _timestamp(self, headers: Mapping[str, str]) -> str | None:
        ts = headers.get(TIMESTAMP_HEADER)
        if ts is None or not _TIMESTAMP.fullmatch(ts):
            return None
        if abs(self._clock().timestamp() - int(ts)) > self._window:
            return None
        return ts

    def precheck(self, headers: Mapping[str, str]) -> bool:
        given = headers.get(SIGNATURE_HEADER)
        return (
            given is not None
            and given.startswith(SIGNATURE_SCHEME + "=")
            and self._timestamp(headers) is not None
        )

    def verify(self, headers: Mapping[str, str], body: bytes) -> bool:
        ts = self._timestamp(headers)
        given = headers.get(SIGNATURE_HEADER)
        if ts is None or given is None:
            return False
        expected = sign(self._secret, ts, body)
        return hmac.compare_digest(expected.encode(), given.encode())

    def raw_mime(self, body: bytes) -> bytes:
        return body


# --- job queue ----------------------------------------------------------------------------
def inbound_job_id(message_id: UUID) -> str:
    """Deterministic arq job id of a message: arq refuses a second job with the same id."""
    return f"inbound:{message_id}"


def resume_job_id(approval_id: UUID) -> str:
    """Deterministic arq job id of an approval's resume (m5b-plan §3.3, §4.3)."""
    return f"resume:{approval_id}"


def release_job_id(draft_id: UUID) -> str:
    """Deterministic arq job id of a released draft's send (M7.B6)."""
    return f"release:{draft_id}"


def suggestion_job_id(request_id: UUID) -> str:
    """Deterministic arq job id of a requested draft (M8.0b)."""
    return f"suggest:{request_id}"


class JobEnqueuer(Protocol):
    async def enqueue_inbound(self, message_id: UUID) -> None:
        """Queue the processing of one stored message; raises when the queue is unreachable."""
        ...

    async def enqueue_resume(self, approval_id: UUID) -> None:
        """Queue the resume of a decided approval (the job gets the approval id only, never a
        token: ruling C); raises when the queue is unreachable."""
        ...

    async def enqueue_release(self, draft_id: UUID) -> None:
        """Queue the send of a released draft; raises when the queue is unreachable."""
        ...

    async def enqueue_suggestion(self, request_id: UUID) -> None:
        """Queue the writing of a requested draft; raises when the queue is unreachable."""
        ...

    async def check_sender(self, message_id: UUID, user_id: UUID) -> list[str] | None:
        """Let the worker check a sender again (M8.9): why it is not verified ([]: it is), or
        None without an answer in time; raises when the queue is unreachable."""
        ...


class _JobPool(Protocol):
    def enqueue_job(self, function: str, *args: Any, **kwargs: Any) -> Awaitable[object]: ...


class ArqEnqueuer:
    """JobEnqueuer on arq. Give a pool, or `redis_settings` to open one on first use."""

    def __init__(
        self, pool: _JobPool | None = None, *, redis_settings: RedisSettings | None = None
    ) -> None:
        self._pool = pool
        self._redis_settings = redis_settings
        self._owned: ArqRedis | None = None

    async def _get_pool(self) -> _JobPool:
        if self._pool is None:
            if self._redis_settings is None:
                raise RuntimeError("ArqEnqueuer needs a pool or redis_settings")
            self._owned = await create_pool(self._redis_settings)
            self._pool = self._owned
        return self._pool

    async def store(self) -> _JobPool:
        """The Valkey client behind the queue (`agent.drafting.text_check`)."""
        return await self._get_pool()

    async def enqueue_inbound(self, message_id: UUID) -> None:
        pool = await self._get_pool()
        # None = a job with this id is already queued or running: that is success.
        await pool.enqueue_job(INBOUND_JOB, str(message_id), _job_id=inbound_job_id(message_id))

    async def enqueue_resume(self, approval_id: UUID) -> None:
        pool = await self._get_pool()
        # None = a job with this id (or its result) still exists: that is success (ARQ2).
        await pool.enqueue_job(RESUME_JOB, str(approval_id), _job_id=resume_job_id(approval_id))

    async def enqueue_release(self, draft_id: UUID) -> None:
        pool = await self._get_pool()
        # None = the job is already queued or running: that is success.
        await pool.enqueue_job(RELEASE_JOB, str(draft_id), _job_id=release_job_id(draft_id))

    async def enqueue_suggestion(self, request_id: UUID) -> None:
        pool = await self._get_pool()
        await pool.enqueue_job(
            SUGGESTION_JOB, str(request_id), _job_id=suggestion_job_id(request_id)
        )

    async def check_sender(self, message_id: UUID, user_id: UUID) -> list[str] | None:
        pool: Any = await self._get_pool()
        key = f"sender-check:{uuid4()}"
        await pool.enqueue_job(
            SENDER_JOB, key, str(message_id), str(user_id), _expires=SENDER_WAIT_S
        )
        found = await pool.blpop([key], timeout=SENDER_WAIT_S)
        return None if found is None else json.loads(found[1])

    async def aclose(self) -> None:
        owned, self._owned = self._owned, None
        if owned is not None:
            self._pool = None
            await owned.aclose()


# --- parsing ------------------------------------------------------------------------------
class InvalidMessage(Exception):
    """The body is not a usable RFC 5322 message (no From address)."""


@dataclass(frozen=True)
class ParsedEmail:
    message_id: str
    in_reply_to: str | None
    references: list[str]
    from_addr: str
    to_addrs: list[str]
    subject: str | None
    headers: dict[str, list[str]]


def _clean(value: object) -> str:
    """Header text that Postgres JSONB/text accepts (no NUL, no lone surrogates)."""
    return str(value).replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _addresses(msg: EmailMessage, name: str) -> list[str]:
    found: list[str] = []
    for header in msg.get_all(name, []):
        for address in getattr(header, "addresses", ()):
            spec = _clean(address.addr_spec).strip().lower()
            if spec and "@" in spec:
                found.append(spec)
    return found


def parse_email(raw: bytes, sha256_hex: str) -> ParsedEmail:
    """Envelope headers of `raw` (the body is the normalizer's job, M3.2)."""
    try:
        msg = email.message_from_bytes(raw, _class=EmailMessage, policy=email.policy.default)
        headers: dict[str, list[str]] = {}
        for name, value in msg.items():
            headers.setdefault(_clean(name), []).append(_clean(value))
        senders = _addresses(msg, "From")
        recipients = _addresses(msg, "To")
        subject = msg.get("Subject")
        own_id = _MSG_ID.search(_clean(msg.get("Message-ID", "")))
        reply_to = _MSG_ID.search(_clean(msg.get("In-Reply-To", "")))
        references = _MSG_ID.findall(" ".join(_clean(v) for v in msg.get_all("References", [])))
    except Exception as err:  # the stdlib parser raises assorted errors on hostile headers
        raise InvalidMessage("unparseable headers") from err
    if not senders:
        raise InvalidMessage("no From address")
    return ParsedEmail(
        message_id=own_id.group(0) if own_id else f"<{sha256_hex}@{GENERATED_ID_DOMAIN}>",
        in_reply_to=reply_to.group(0) if reply_to else None,
        references=references,
        from_addr=senders[0],
        to_addrs=recipients,
        subject=None if subject is None else _clean(subject),
        headers=headers,
    )


# --- the database transaction -------------------------------------------------------------
@dataclass(frozen=True)
class Ingested:
    status: Literal["accepted", "duplicate"]
    ticket_id: UUID
    ticket_no: int
    message_id: UUID
    processed: bool

    def body(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "ticket_id": str(self.ticket_id),
            "ticket_no": self.ticket_no,
            "message_id": str(self.message_id),
        }


async def _find_duplicate(session: AsyncSession, rfc_message_id: str) -> Ingested | None:
    row = (
        await session.execute(
            select(Message.id, Message.processed_at, Ticket.id, Ticket.ticket_no)
            .join(Ticket, Ticket.id == Message.ticket_id)
            .where(Message.message_id == rfc_message_id)
        )
    ).first()
    if row is None:
        return None
    return Ingested("duplicate", row[2], row[3], row[0], processed=row[1] is not None)


async def _ticket_of_message(session: AsyncSession, rfc_message_id: str) -> Ticket | None:
    stmt = (
        select(Ticket)
        .join(Message, Message.ticket_id == Ticket.id)
        .where(Message.message_id == rfc_message_id)
        .with_for_update(of=Ticket)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _find_thread(
    session: AsyncSession, parsed: ParsedEmail
) -> tuple[Ticket | None, ThreadedBy]:
    """In-Reply-To, then References from last to first, then the subject token `[HL-#n]`."""
    if parsed.in_reply_to is not None:
        ticket = await _ticket_of_message(session, parsed.in_reply_to)
        if ticket is not None:
            return ticket, "in_reply_to"
    for reference in reversed(parsed.references):
        ticket = await _ticket_of_message(session, reference)
        if ticket is not None:
            return ticket, "references"
    token = _SUBJECT_TOKEN.search(parsed.subject or "")
    if token is not None:
        stmt = select(Ticket).where(Ticket.ticket_no == int(token.group(1))).with_for_update()
        ticket = (await session.execute(stmt)).scalar_one_or_none()
        if ticket is not None:
            return ticket, "subject_token"
    return None, "none"


async def ingest(
    session: AsyncSession,
    parsed: ParsedEmail,
    *,
    raw_uri: str,
    raw_sha256: str,
    now: datetime,
) -> Ingested:
    """Store one inbound message on its ticket (no commit). Duplicates change nothing."""
    duplicate = await _find_duplicate(session, parsed.message_id)
    if duplicate is not None:
        return duplicate

    target, threaded_by = await _find_thread(session, parsed)
    if target is None:
        ticket = await open_ticket(session, now)
    elif routes_to_new_ticket(target, now):
        # The worker routes a message whose ticket was closed after this point with the same
        # functions (`agent.runs.move`, M5.1c).
        ticket = await open_linked_ticket(session, target, now)
    else:
        # Also a resolved ticket inside the window: appended only. Reopening needs to know who
        # sent the message, which only the worker knows (identify_sender).
        ticket = target

    # Never a buyer, a contact or `sender_verified` here (owner item A).
    message = Message(
        ticket_id=ticket.id,
        direction="inbound",
        channel="email",
        message_id=parsed.message_id,
        in_reply_to=parsed.in_reply_to,
        references=list(parsed.references),
        from_addr=parsed.from_addr,
        to_addrs=list(parsed.to_addrs),
        subject=parsed.subject,
        headers=dict(parsed.headers),
        raw_uri=raw_uri,
        raw_sha256=raw_sha256,
        received_at=now,
    )
    session.add(message)
    await session.flush()
    await append_event(
        session,
        ticket_id=ticket.id,
        type="message.received",
        actor=ACTOR,
        payload={
            "message_id": str(message.id),
            "rfc_message_id": parsed.message_id,
            "raw_sha256": raw_sha256,
            "threaded_by": threaded_by,
        },
    )
    return Ingested("accepted", ticket.id, ticket.ticket_no, message.id, processed=False)


async def _store(
    session_factory: SessionFactory,
    parsed: ParsedEmail,
    *,
    raw_uri: str,
    raw_sha256: str,
    now: datetime,
) -> Ingested:
    async with session_factory() as session:
        try:
            result = await ingest(session, parsed, raw_uri=raw_uri, raw_sha256=raw_sha256, now=now)
            await session.commit()
        except IntegrityError:
            # A concurrent delivery of the same Message-ID won the unique index.
            await session.rollback()
            duplicate = await _find_duplicate(session, parsed.message_id)
            if duplicate is None:
                raise
            return duplicate
        except BaseException:
            await session.rollback()
            raise
        return result


async def store_mail(
    raw: bytes, *, session_factory: SessionFactory, object_store: ObjectStore, now: datetime
) -> Ingested:
    """Store one mail and its rows; `InvalidMessage` when it is none. The caller queues it."""
    digest = hashlib.sha256(raw).hexdigest()
    parsed = parse_email(raw, digest)
    raw_uri = await object_store.put(raw_mime_key(digest), raw, content_type="message/rfc822")
    return await _store(session_factory, parsed, raw_uri=raw_uri, raw_sha256=digest, now=now)


# --- HTTP -----------------------------------------------------------------------------------
def _error(status_code: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status_code)


async def _read_capped(request: Request, limit: int) -> bytes | None:
    """The request body, or None as soon as it is known to exceed `limit` bytes."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isascii() and declared.isdigit() and int(declared) > limit:
        return None
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def build_router(
    *,
    adapters: Mapping[str, InboundEmailAdapter],
    session_factory: SessionFactory,
    object_store: ObjectStore,
    enqueuer: JobEnqueuer,
    clock: Clock,
    max_body_bytes: int,
) -> APIRouter:
    router = APIRouter(prefix="/v1")

    @router.post("/inbound/email/{provider}")
    async def inbound_email(provider: str, request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        adapter = adapters.get(provider)
        if adapter is None:
            return _error(404, "unknown_provider")
        if not adapter.precheck(request.headers):
            return _error(401, "invalid_signature")
        body = await _read_capped(request, max_body_bytes)
        if body is None:
            return _error(413, "payload_too_large")
        if not adapter.verify(request.headers, body):
            return _error(401, "invalid_signature")

        raw = adapter.raw_mime(body)
        try:
            result = await store_mail(
                raw, session_factory=session_factory, object_store=object_store, now=clock()
            )
        except InvalidMessage:
            digest = hashlib.sha256(raw).hexdigest()
            _log.warning("inbound.invalid_message", provider=provider, raw_sha256=digest)
            return _error(400, "invalid_message")
        if not result.processed:
            try:
                await enqueuer.enqueue_inbound(result.message_id)
            except Exception as err:
                # The rows are committed; 503 makes the provider retry, which enqueues again.
                _log.error(
                    "inbound.enqueue_failed",
                    message_id=str(result.message_id),
                    error_type=type(err).__name__,
                )
                return _error(503, "enqueue_failed")
        _log.info(
            "inbound.stored",
            provider=provider,
            status=result.status,
            ticket_no=result.ticket_no,
            message_id=str(result.message_id),
        )
        return JSONResponse(result.body())

    return router


__all__ = [
    "ArqEnqueuer",
    "GenericAdapter",
    "InboundEmailAdapter",
    "InvalidMessage",
    "JobEnqueuer",
    "ParsedEmail",
    "SessionFactory",
    "build_router",
    "inbound_job_id",
    "ingest",
    "open_linked_ticket",
    "parse_email",
    "release_job_id",
    "resume_job_id",
    "routes_to_new_ticket",
    "sign",
    "store_mail",
    "suggestion_job_id",
]
