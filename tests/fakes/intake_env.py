"""Test environment for the email intake (M3.1 onwards): the real FastAPI app in-process, an
in-memory object store, a recording enqueuer, a fixed clock, and the dev Postgres inside ONE
outer connection-level transaction that is rolled back at close.

Why the outer transaction: `app.ticket_events` is append-only (rows cannot be cleaned up) and the
feature files use fixed values (ticket HL-#100231, fixed Message-IDs). Sessions are bound to the
connection with `join_transaction_mode="create_savepoint"`, so every `session.commit()` of the
code under test only releases a savepoint and nothing survives `close()`. The one thing that is
not rolled back is the sequence guard in `open()` (sequences are not transactional).

The signature is computed here with `hmac`/`hashlib` directly, NOT with `api.inbound.sign`, so
every request in the intake tests pins the wire contract.

The not-yet-existing modules (`api.inbound`, `common.storage`, the new `create_app` keywords) are
reached through `importlib` / `Any` so this file type-checks before the implementation exists.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from common.config import Settings
from common.db import create_engine
from common.tickets.models import Attachment, Message, Ticket, TicketEvent
from common.time import BusinessCalendar
from fakes import deployed
from fakes.agent_api import lookup
from fakes.classify_env import DEFAULT_CLASSIFICATION
from fakes.contacts import FakeContactLookup
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.outbound import RecordingOutboundMail

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXED_NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
TEST_SECRET = "intake-test-secret-0123456789abcdef"  # 35 bytes
MAX_BODY = 64 * 1024  # small body limit so the 413 test needs no huge payload
ENDPOINT = "/v1/inbound/email/generic"
AUTHSERV_ID = "mx.harborline.example"  # authserv-id of our own MTA in Authentication-Results
STORE_BUCKET = "test"
TICKET_NO_FLOOR = 100500  # the feature file's HL-#100231 must never come from the sequence

SessionFactory = async_sessionmaker[AsyncSession]
# M5.1b: the job acquires the ticket's lease and hands the pipeline the message id and the lease;
# the pipeline opens its own short transactions (no session crosses a node).
Pipeline = Callable[[UUID, Any], Awaitable[None]]


async def _raise_ticket_no(owner_url: str) -> None:
    """The next ticket number is above TICKET_NO_FLOOR (setval is not transactional)."""
    engine = create_engine(owner_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "SELECT setval('app.ticket_no_seq', :floor) "
                    "WHERE (SELECT last_value FROM app.ticket_no_seq) < :floor"
                ),
                {"floor": TICKET_NO_FLOOR},
            )
    finally:
        await engine.dispose()


def sign_independent(secret: str, timestamp: str, body: bytes) -> str:
    """The documented wire format: v1=hex(HMAC-SHA256(secret, timestamp + "." + body))."""
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "v1=" + mac.hexdigest()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def raw_mime_key_for(digest: str) -> str:
    """The documented object key of a raw message (independent of common.storage.raw_mime_key)."""
    return f"raw/{digest}.eml"


def make_settings(secret: str | None = TEST_SECRET, **extra: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://u:p@h/db",
        "valkey_url": "redis://h:6379/1",
        "email_webhook_secret": secret,
        "email_max_body_bytes": MAX_BODY,
        "s3_bucket": "test",
    }
    values.update(deployed.settings_values("api"))  # what the api is deployed with (R6)
    values.update(extra)
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


class RecordingEnqueuer:
    """JobEnqueuer fake: records every attempt; the first `fail_times` attempts raise."""

    def __init__(self, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.attempts: list[UUID] = []
        self.enqueued: list[UUID] = []

    async def enqueue_inbound(self, message_id: UUID) -> None:
        self.attempts.append(message_id)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ConnectionError("valkey unavailable")
        self.enqueued.append(message_id)


class ForbiddenSessionFactory:
    """Session factory that must stay unused: counts calls and fails them. Requests refused
    before any DB access leave `calls == 0`; a request that passed verification makes `calls > 0`
    (whatever the app then does with the failure)."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, *_a: Any, **_k: Any) -> Any:
        self.calls += 1
        raise RuntimeError("database used")


class CountingPipeline:
    """Worker pipeline stand-in: counts the messages it saw, optionally raising once."""

    def __init__(self, fail_with: Exception | None = None) -> None:
        self.seen: list[UUID] = []
        self.fail_with = fail_with

    async def __call__(self, message_id: UUID, lease: Any) -> None:
        self.seen.append(message_id)
        if self.fail_with is not None:
            err, self.fail_with = self.fail_with, None
            raise err


def build_app(
    settings: Settings,
    *,
    session_factory: Any = None,
    store: Any = None,
    enqueuer: Any = None,
    clock: Callable[[], datetime] | None = None,
    reply_guard: Any = None,
) -> Any:
    create_app: Any = importlib.import_module("api.app").create_app
    extra: dict[str, Any] = {} if reply_guard is None else {"reply_guard": reply_guard}  # M6.2b
    return create_app(
        settings,
        checks={},  # no engine, no readiness probes
        session_factory=session_factory
        if session_factory is not None
        else ForbiddenSessionFactory(),
        object_store=store if store is not None else new_store(),
        enqueuer=enqueuer if enqueuer is not None else RecordingEnqueuer(),
        clock=clock or (lambda: FIXED_NOW),
        **extra,
    )


def new_store() -> Any:
    return importlib.import_module("common.storage").InMemoryObjectStore(STORE_BUCKET)


async def post_raw(app: Any, raw: bytes, headers: dict[str, str], path: str = ENDPOINT) -> Any:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        return await client.post(path, content=raw, headers=headers)


def signed_headers(
    raw: bytes, *, secret: str = TEST_SECRET, now: datetime = FIXED_NOW, skew: int = 0
) -> dict[str, str]:
    ts = str(int(now.timestamp()) + skew)
    return {
        "Content-Type": "message/rfc822",
        "X-Harborline-Timestamp": ts,
        "X-Harborline-Signature": sign_independent(secret, ts, raw),
    }


@dataclass
class IntakeEnv:
    engine: AsyncEngine
    conn: AsyncConnection
    factory: SessionFactory
    store: Any
    enqueuer: RecordingEnqueuer
    app: Any
    now: datetime = FIXED_NOW
    secret: str = field(default=TEST_SECRET, repr=False)
    last_request: tuple[bytes, dict[str, str]] | None = field(default=None, repr=False)
    fast_model: FakeChatModel | None = field(default=None, repr=False)  # of the last process()
    outbound: RecordingOutboundMail | None = field(default=None, repr=False)
    contacts: Any = field(default=None, repr=False)  # of the last process()
    # owner rule 2026-12-21: a test that sends sets its OWN verified-contact address here; the
    # default lookup of `process` then knows it as Anna (the reply rate limit counts per recipient)
    own_address: str | None = field(default=None, repr=False)
    mcp: Any = field(default=None, repr=False)  # RecordingMcp of the last process()
    reasoning_model: Any = field(default=None, repr=False)  # of the last process()
    sleeps: Any = field(default=None, repr=False)  # SleepRecorder of the last process() (M5.2)
    _trans: Any = None

    # --- lifecycle -------------------------------------------------------------------------
    @classmethod
    async def open(cls, *, enqueue_failures: int = 0, role: str = "owner") -> IntakeEnv:
        """`role="api"` (T-ROLE-2): the connection is `app_api`, the role compose `api` runs as,
        so the webhook queries are checked against its grants; used by the webhook-only tests
        (fixture `intake_api`). Tests that also run the worker pipeline on this connection
        (`process`, `run_worker`) need the worker's tables (ticket_run_leases,
        graph_node_effects), which `app_api` must not have, and one rolled-back transaction
        cannot span two roles: they keep the owner connection (`role="owner"`, default)."""
        settings = Settings(_env_file=REPO_ROOT / ".env")  # pyright: ignore[reportCallIssue]
        if role == "api":
            secret: Any = getattr(settings, "api_database_url", None)
            if secret is None:
                raise AssertionError("API_DATABASE_URL is not configured (make env)")
            url = deployed.checked_url(secret, "api", "DATABASE_URL")  # R6: the api's role
        else:
            url = deployed.checked_url(settings.database_url, "owner", "DATABASE_URL")
        # Only the owner may set the sequence (on a fresh database it is still below the floor).
        await _raise_ticket_no(deployed.checked_url(settings.database_url, "owner", "DATABASE_URL"))
        engine = create_engine(url)
        conn = await engine.connect()
        trans = await conn.begin()
        try:
            factory = async_sessionmaker(
                bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
            )
            store = new_store()
            enqueuer = RecordingEnqueuer(fail_times=enqueue_failures)
            env = cls(engine, conn, factory, store, enqueuer, app=None, _trans=trans)
            env.app = build_app(
                make_settings(),
                session_factory=factory,
                store=store,
                enqueuer=enqueuer,
                clock=lambda: env.now,
            )
        except BaseException:
            await trans.rollback()
            await conn.close()
            await engine.dispose()
            raise
        return env

    async def close(self) -> None:
        try:
            await self._trans.rollback()
        finally:
            await self.conn.close()
            await self.engine.dispose()

    def allow_large_bodies(self, limit: int) -> None:
        """Rebuild the app with a bigger `email_max_body_bytes` (the default here is 64 KB)."""
        self.app = build_app(
            make_settings(email_max_body_bytes=limit),
            session_factory=self.factory,
            store=self.store,
            enqueuer=self.enqueuer,
            clock=lambda: self.now,
        )

    # --- requests --------------------------------------------------------------------------
    async def deliver(
        self,
        raw: bytes,
        *,
        headers: dict[str, str] | None = None,
        secret: str | None = None,
        skew: int = 0,
        path: str = ENDPOINT,
    ) -> Any:
        """POST `raw` signed with the test secret (or `headers` exactly as given)."""
        if headers is None:
            headers = signed_headers(raw, secret=secret or self.secret, now=self.now, skew=skew)
        self.last_request = (raw, dict(headers))
        return await post_raw(self.app, raw, headers, path)

    async def redeliver_last(self) -> Any:
        """The very same request again (same body, timestamp and signature)."""
        assert self.last_request is not None
        raw, headers = self.last_request
        return await post_raw(self.app, raw, headers)

    # --- arranging rows --------------------------------------------------------------------
    async def add_ticket(
        self,
        *,
        ticket_no: int | None = None,
        status: str = "awaiting_customer",
        buyer_id: str | None = None,
        updated_at: datetime | None = None,
        primary_intent: str | None = None,
        priority: str | None = None,
        sla_due_at: datetime | None = None,
    ) -> Ticket:
        kw: dict[str, Any] = {"status": status, "buyer_id": buyer_id}
        if primary_intent is not None:
            kw["primary_intent"] = primary_intent
        if priority is not None:
            kw["priority"] = priority
        if sla_due_at is not None:
            kw["sla_due_at"] = sla_due_at
        if ticket_no is not None:
            kw["ticket_no"] = ticket_no
        if updated_at is not None:
            kw["updated_at"] = updated_at
        ticket = Ticket(**kw)
        async with self.factory() as s:
            s.add(ticket)
            await s.commit()
            await s.refresh(ticket)
        return ticket

    async def add_outbound(self, ticket: Ticket, message_id: str) -> Message:
        msg = Message(
            ticket_id=ticket.id,
            direction="outbound",
            message_id=message_id,
            from_addr="support@harborline.example",
            to_addrs=["anna.berg@nordhavn.example"],
            subject=f"Your shipment [{ticket.ref}]",
            received_at=self.now - timedelta(hours=1),
            processed_at=self.now - timedelta(hours=1),
        )
        async with self.factory() as s:
            s.add(msg)
            await s.commit()
        return msg

    async def age_ticket(self, ticket: Ticket, *, days: float, status: str) -> None:
        """Put the ticket into `status` with `updated_at` = `days` before the clock."""
        async with self.factory() as s:
            row = await s.get(Ticket, ticket.id)
            assert row is not None
            row.status = status
            row.updated_at = self.now - timedelta(days=days)
            await s.commit()

    # --- reading rows ----------------------------------------------------------------------
    async def count_tickets(self) -> int:
        async with self.factory() as s:
            return (await s.execute(select(func.count()).select_from(Ticket))).scalar_one()

    async def count_messages(self) -> int:
        async with self.factory() as s:
            return (await s.execute(select(func.count()).select_from(Message))).scalar_one()

    async def count_events(self) -> int:
        async with self.factory() as s:
            return (await s.execute(select(func.count()).select_from(TicketEvent))).scalar_one()

    async def ticket(self, ticket_id: UUID | str) -> Ticket:
        async with self.factory() as s:
            row = await s.get(Ticket, UUID(str(ticket_id)))
            assert row is not None, f"no ticket {ticket_id}"
            return row

    async def ticket_by_no(self, ticket_no: int) -> Ticket:
        async with self.factory() as s:
            return (
                await s.execute(select(Ticket).where(Ticket.ticket_no == ticket_no))
            ).scalar_one()

    async def message(self, message_id: UUID | str) -> Message:
        async with self.factory() as s:
            row = await s.get(Message, UUID(str(message_id)))
            assert row is not None, f"no message {message_id}"
            return row

    async def messages_of(
        self, ticket_id: UUID | str, direction: str | None = None
    ) -> list[Message]:
        stmt = select(Message).where(Message.ticket_id == UUID(str(ticket_id)))
        if direction is not None:
            stmt = stmt.where(Message.direction == direction)
        async with self.factory() as s:
            return list((await s.execute(stmt.order_by(Message.received_at, Message.id))).scalars())

    async def attachments_of(self, message_id: UUID | str) -> list[Attachment]:
        stmt = select(Attachment).where(Attachment.message_id == UUID(str(message_id)))
        async with self.factory() as s:
            rows = (await s.execute(stmt.order_by(Attachment.filename, Attachment.id))).scalars()
            return list(rows)

    async def events_of(self, ticket_id: UUID | str) -> list[TicketEvent]:
        stmt = select(TicketEvent).where(TicketEvent.ticket_id == UUID(str(ticket_id)))
        async with self.factory() as s:
            return list((await s.execute(stmt.order_by(TicketEvent.id))).scalars())

    # --- worker ----------------------------------------------------------------------------
    async def run_worker(self, message_id: UUID | str, pipeline: Pipeline | None = None) -> str:
        job: Any = importlib.import_module("worker.main").process_inbound_message
        ctx: dict[str, Any] = {
            "session_factory": self.factory,
            "pipeline": pipeline if pipeline is not None else CountingPipeline(),
            "holder": "test-worker",
            "clock": lambda: self.now,
        }
        return await job(ctx, str(message_id))

    async def process(
        self,
        message_id: UUID | str,
        *,
        fast: FakeChatModel | None = None,
        classify: list[FakeResponse] | None = None,
        router: Any = None,
        outbound: RecordingOutboundMail | None = None,
        contacts: Any = None,
        authserv_id: str = AUTHSERV_ID,
        calendar: Any = None,
        mcp: Any = None,
        reasoning: Any = None,
        sleep: Any = None,
        expect: str | tuple[str, ...] = "processed",
        deps_extra: dict[str, Any] | None = None,
    ) -> Any:
        """Run the worker job with the real pipeline (`build_pipeline`) and return its RunResult.

        `fast` is the "fast" model (default: a fake without responses, which fails when called);
        `classify` (M3.4) are the answers of the `classify` node, appended AFTER the answers `fast`
        already holds (translation and image descriptions run before it): by default one valid,
        confident `order_status` classification, `[]` for none. They are only consumed when the
        run reaches `classify`. `router` replaces the whole model router (then `classify` is
        not added: put the answers in the router's models). `contacts` is the ContactLookup
        (default: a FakeContactLookup that knows Anna Berg, an unverified contact of her buyer
        and a verified contact of another buyer). The model, the outbound fake and the lookup are
        kept in `self.fast_model` / `self.outbound` / `self.contacts` for assertions.
        M5.2: the run also executes the SOP of its intent. By default `mcp` is a recording
        commerce-mcp over a fresh fake ERP (`self.mcp` afterwards), `reasoning` is the
        `AutoGatherModel` (gathers what the SOP's tools offer, then finishes) and one extraction
        answer is queued after the classification for the facts only the buyer states.
        `calendar` (M3 gate round 1) is the `BusinessCalendar` of the SLA; the default is the
        calendar the SLA tests assume (`BusinessCalendar()`, Asia/Shanghai 09-18 Mon-Fri). It is
        handed to `GraphDeps(calendar=...)` as soon as that field exists.
        M5.2 part 2a: `sleep` is `GraphDeps.sleep` (the wait between contact-lookup retries);
        the default returns at once and records the delays in `self.sleeps` (`SleepRecorder`),
        once the field exists.
        """
        deps_cls: Any = lookup("GraphDeps", "graph", "pipeline")
        build_pipeline: Any = lookup("build_pipeline", "pipeline", "graph")
        sop_env: Any = importlib.import_module("fakes.sop_env")
        self.fast_model = fast if fast is not None else FakeChatModel(responses=[])
        if router is None:
            self.fast_model.responses.extend(
                [DEFAULT_CLASSIFICATION] if classify is None else classify
            )
            self.fast_model.responses.append(sop_env.extraction_response())
        self.mcp = mcp if mcp is not None else sop_env.default_mcp()
        self.reasoning_model = (
            reasoning if reasoning is not None else sop_env.AutoGatherModel(responses=[])
        )
        self.outbound = outbound if outbound is not None else RecordingOutboundMail()
        if contacts is None and self.own_address is not None:
            from fakes.contacts import contacts_for

            contacts = FakeContactLookup(contacts_for(self.own_address))
        self.contacts = contacts if contacts is not None else FakeContactLookup()
        models = (
            router
            if router is not None
            else sop_env.gather_router(
                {"fast": self.fast_model, "reasoning": self.reasoning_model}, self.reasoning_model
            )
        )
        extra: dict[str, Any] = {
            "session_factory": self.factory,  # M5.1b: a factory, no session
            "mcp_call_tool": self.mcp,
            "mcp_tool_schemas": sop_env.default_schemas(self.mcp),
        }
        self.sleeps = sleep if sleep is not None else sop_env.SleepRecorder()
        extra.update(sop_env.sleep_kwargs(deps_cls, self.sleeps))
        extra.update(deps_extra or {})  # M6.1: e.g. the KB embedder and reranker of the drafter
        if calendar is not None or "calendar" in getattr(deps_cls, "__dataclass_fields__", {}):
            extra["calendar"] = calendar if calendar is not None else BusinessCalendar()
        pipeline = build_pipeline(
            deps_cls(
                object_store=self.store,
                models=models,
                outbound=self.outbound,
                clock=lambda: self.now,
                contacts=self.contacts,
                authserv_id=authserv_id,
                **extra,
            ),
            checkpointer=InMemorySaver(),
        )
        results: list[Any] = []

        async def capturing(message_id: UUID, lease: Any) -> Any:
            result = await pipeline(message_id, lease)
            results.append(result)
            return result

        job: Any = importlib.import_module("worker.main").process_inbound_message
        ctx: dict[str, Any] = {
            "session_factory": self.factory,
            "pipeline": capturing,
            "holder": "test-worker",
            "clock": lambda: self.now,
        }
        got = await job(ctx, str(message_id))
        # "parked" (M5.4c): the run asks for an approval and waits at the interrupt
        assert got in ((expect,) if isinstance(expect, str) else expect), got
        return results[0]
