# ruff: noqa: S608, PT017
"""Environment for the durable-run tests (M5.1b): COMMITTED rows on the dev Postgres.

`IntakeEnv` keeps everything in one rolled-back connection, which cannot show what a second
connection sees (row locks, `idle in transaction` sessions, a second worker, a killed process).
This environment therefore commits. `app.ticket_events` is append-only, so a run leaves its
(uniquely named) rows behind: every mail here has a fresh Message-ID and creates a fresh ticket,
so tests never collide and never depend on leftovers.

Two database roles, as in production: the webhook writes as `app`; the worker side (job,
pipeline nodes, probes) connects as `app_worker` (`CHECKPOINT_DATABASE_URL`, plain DSN converted
to asyncpg for SQLAlchemy and used as is by the psycopg checkpointer). The object store is a
directory, so a child process sees the raw mail the parent's webhook stored.

Fakes defined here (no network, no real model):
- `HookedChatModel`: a `FakeChatModel` that awaits `hook(call_index)` before answering;
- `HookedContacts`: a `FakeContactLookup` that awaits `hook()` inside the lookup;
- `FlakySaver`: an in-memory checkpointer that raises `SimulatedCrash` once, on the first write
  after `arm()` (the node's effect has been committed by then, its checkpoint has not);
- `SpyGraph`: wraps a compiled graph and records every `ainvoke`;
- `probe_locks`: opens a SECOND connection and reports whether the message row, the ticket row
  and any `idle in transaction` session of the worker role were held at that moment.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from psycopg import AsyncConnection
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row
from pydantic import ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from common.config import Settings
from common.db import create_engine
from common.tickets.models import Message, Ticket, TicketEvent
from common.time import BusinessCalendar, utcnow
from fakes import deployed
from fakes.classify_env import DEFAULT_CLASSIFICATION
from fakes.contacts import DEFAULT_CONTACTS, FakeContactLookup, contacts_for, fresh_address
from fakes.eml import build_eml
from fakes.fake_chat_model import FakeChatModel
from fakes.intake_env import (
    AUTHSERV_ID,
    FIXED_NOW,
    TEST_SECRET,
    TICKET_NO_FLOOR,
    RecordingEnqueuer,
    build_app,
    make_settings,
    post_raw,
    signed_headers,
)
from fakes.outbound import RecordingOutboundMail

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "lg_checkpoints"


class Lazy:
    """`Lazy("agent.runs.lease").acquire` imports on first use, so a missing module fails the
    test that needs it (ModuleNotFoundError at the call) instead of the whole collection."""

    def __init__(self, module: str) -> None:
        self._module = module

    def __getattr__(self, name: str) -> Any:
        return getattr(importlib.import_module(self._module), name)


class SimulatedCrash(Exception):
    """A process dying at a chosen moment (raised by the fakes below)."""


# --- object store shared between processes ----------------------------------------------------
class DirObjectStore:
    """`common.storage.ObjectStore` on a directory (parent and child process share it)."""

    def __init__(self, root: Path, bucket: str = "test") -> None:
        self.root, self.bucket = root, bucket
        root.mkdir(parents=True, exist_ok=True)

    async def put(self, key: str, data: bytes, *, content_type: str) -> str:
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return f"s3://{self.bucket}/{key}"

    async def get(self, key: str) -> bytes:
        return (self.root / key).read_bytes()

    async def exists(self, key: str) -> bool:
        return (self.root / key).is_file()


# --- hooked fakes -----------------------------------------------------------------------------
class HookedChatModel(FakeChatModel):
    """Awaits `hook(index)` (index = number of calls entered before this one) before the
    recorded answer is produced; `entered` counts calls that started."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    hook: Any = Field(default=None, exclude=True)
    entered: int = 0

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        from fakes import m61_env  # M6.1: answers the drafter's request; None for any other

        drafted = m61_env.draft_result(self, messages)
        if drafted is not None:
            return drafted  # not counted in `entered`: a crash hook never sees a draft call
        index = self.entered
        self.entered += 1
        if self.hook is not None:
            await self.hook(index)
        return self._generate(messages, stop=stop, **kwargs)


class HookedContacts(FakeContactLookup):
    """`FakeContactLookup` that awaits `hook()` while the lookup is in flight."""

    def __init__(self, hook: Callable[[], Awaitable[None]] | None = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.hook = hook

    async def find_by_email(self, address: str) -> Any:
        if self.hook is not None:
            await self.hook()
        return await super().find_by_email(address)


class FlakySaver(InMemorySaver):
    """In-memory checkpointer that fails ONCE on its first write after `arm()`.

    Armed from inside the classify model call, the first write after it is the checkpoint of the
    classify superstep: classify's effect is committed, its checkpoint is not.
    """

    def __init__(self) -> None:
        super().__init__()
        self.armed = False
        self.failures = 0

    def arm(self) -> None:
        self.armed = True

    def _maybe_fail(self) -> None:
        if self.armed:
            self.armed = False
            self.failures += 1
            raise SimulatedCrash("process died between the node's commit and its checkpoint")

    async def aput_writes(self, *args: Any, **kwargs: Any) -> None:
        self._maybe_fail()
        await super().aput_writes(*args, **kwargs)

    async def aput(self, *args: Any, **kwargs: Any) -> Any:
        self._maybe_fail()
        return await super().aput(*args, **kwargs)


class SpyGraph:
    """Delegates to a compiled graph; keeps `(input, config, kwargs)` of every `ainvoke`."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.invocations: list[tuple[Any, Any, dict[str, Any]]] = []

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        self.invocations.append((input, config, dict(kwargs)))
        return await self.inner.ainvoke(input, config, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def spy_on_build_graph(monkeypatch: Any) -> list[SpyGraph]:
    """Make `agent.pipeline.build_graph` return `SpyGraph`s; returns the list they land in."""
    pipeline_mod: Any = importlib.import_module("agent.pipeline")
    real = pipeline_mod.build_graph
    spies: list[SpyGraph] = []

    def build(*args: Any, **kwargs: Any) -> SpyGraph:
        spy = SpyGraph(real(*args, **kwargs))
        spies.append(spy)
        return spy

    monkeypatch.setattr(pipeline_mod, "build_graph", build)
    return spies


# --- connections and settings -----------------------------------------------------------------
def _settings() -> Settings:
    return Settings(_env_file=REPO_ROOT / ".env")  # pyright: ignore[reportCallIssue]


def worker_dsn() -> str:
    """psycopg DSN of the worker role (`CHECKPOINT_DATABASE_URL`)."""
    secret = _settings().checkpoint_database_url
    assert secret is not None, "CHECKPOINT_DATABASE_URL is not configured (make env, make up)"
    url = secret.get_secret_value()
    deployed.check_role("worker", "CHECKPOINT_DATABASE_URL", url)  # R6: as deployed
    return url


def make_worker_engine() -> AsyncEngine:
    return create_engine(worker_dsn().replace("postgresql://", "postgresql+asyncpg://", 1))


@asynccontextmanager
async def open_saver() -> AsyncIterator[Any]:
    """An `AsyncPostgresSaver` of the worker role on schema lg_checkpoints (own connection)."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    conninfo = make_conninfo(worker_dsn(), options=f"-csearch_path={SCHEMA}")
    conn = await AsyncConnection[DictRow].connect(
        conninfo, autocommit=True, prepare_threshold=0, row_factory=dict_row
    )
    async with conn:
        yield AsyncPostgresSaver(conn)


def make_deps(
    *,
    store: Any,
    session_factory: Any,
    fast: FakeChatModel,
    contacts: Any,
    clock: Callable[[], datetime] = utcnow,
    mcp: Any = None,
    reasoning: Any = None,
    sleep: Any = None,
) -> Any:
    """`GraphDeps` with a session FACTORY (M5.1b), fake models and a recording outbound.

    M5.2: the run executes the SOP of its intent. By default `mcp` is a recording commerce-mcp
    over a fresh fake ERP, `reasoning` is the `AutoGatherModel` and one extraction answer is
    queued on `fast` after its recorded answers."""
    deps_cls: Any = importlib.import_module("agent.deps").GraphDeps
    sop_env: Any = importlib.import_module("fakes.sop_env")
    fast.responses.append(sop_env.extraction_response())
    mcp = mcp if mcp is not None else sop_env.default_mcp()
    gather = reasoning if reasoning is not None else sop_env.AutoGatherModel(responses=[])
    return deps_cls(
        object_store=store,
        models=sop_env.gather_router({"fast": fast, "reasoning": gather}, gather),
        outbound=RecordingOutboundMail(),
        clock=clock,
        contacts=contacts,
        authserv_id=AUTHSERV_ID,
        calendar=BusinessCalendar(),
        session_factory=session_factory,
        mcp_call_tool=mcp,
        mcp_tool_schemas=sop_env.default_schemas(mcp),
        **sop_env.sleep_kwargs(deps_cls, sleep),
    )


def classify_hook_model(
    hook: Callable[[int], Awaitable[None]] | None = None, *, responses: int = 1
) -> HookedChatModel:
    return HookedChatModel(responses=[DEFAULT_CLASSIFICATION] * responses, hook=hook)


# --- the environment --------------------------------------------------------------------------
@dataclass
class LockProbe:
    message_row_locked: bool
    ticket_row_locked: bool
    idle_in_transaction: int  # sessions of the worker role, other than the probe's own


@dataclass
class DurableEnv:
    app_engine: AsyncEngine
    worker_engine: AsyncEngine
    app_factory: async_sessionmaker[AsyncSession]
    factory: async_sessionmaker[AsyncSession]  # the worker role's: what jobs and nodes use
    store: DirObjectStore
    app: Any
    probes: list[LockProbe] = field(default_factory=list[LockProbe])
    delivered: list[UUID] = field(default_factory=list[UUID])  # tickets of the mails it delivered
    # M6.3: this env's own verified contact of B-10421; its mail comes from here and its replies
    # go here, so the 24 h reply rate limit never sees another test's rows
    address: str = field(default_factory=fresh_address)

    @classmethod
    async def open(cls, root: Path) -> DurableEnv:
        settings = _settings()
        api_url = settings.database_url.get_secret_value()
        deployed.check_role("owner", "DATABASE_URL", api_url)  # R6: the api's role
        app_engine = create_engine(api_url)
        worker_engine = make_worker_engine()
        async with app_engine.begin() as conn:
            await conn.execute(
                text(
                    "SELECT setval('app.ticket_no_seq', :floor) "
                    "WHERE (SELECT last_value FROM app.ticket_no_seq) < :floor"
                ),
                {"floor": TICKET_NO_FLOOR},
            )
        app_factory = async_sessionmaker(app_engine, expire_on_commit=False)
        store = DirObjectStore(root / "store")
        app = build_app(
            make_settings(),
            session_factory=app_factory,
            store=store,
            enqueuer=RecordingEnqueuer(),
            clock=lambda: FIXED_NOW,
        )
        return cls(
            app_engine,
            worker_engine,
            app_factory,
            async_sessionmaker(worker_engine, expire_on_commit=False),
            store,
            app,
        )

    async def close(self) -> None:
        await self.app_engine.dispose()
        await self.worker_engine.dispose()

    # --- arranging --------------------------------------------------------------------------
    async def deliver_mail(
        self,
        *,
        body: str = "Hello,\n\nWhere is our order with PO NH-4471?\n",
        in_reply_to: str | None = None,
    ) -> dict[str, Any]:
        """Webhook-deliver a fresh mail from Anna Berg (own Message-ID, new ticket unless
        `in_reply_to` names the Message-ID header of an earlier mail). Returns the JSON ids plus
        `rfc_message_id`."""
        rfc_id = f"<{uuid4().hex}@nordhavn.example>"
        raw = build_eml(
            message_id=rfc_id,
            sender=self.address,
            subject="Order question",
            body=body,
            in_reply_to=in_reply_to,
            references=in_reply_to,
        )
        headers = signed_headers(raw, secret=TEST_SECRET, now=FIXED_NOW)
        r = await post_raw(self.app, raw, headers)
        assert r.status_code == 200, r.text
        ids: dict[str, Any] = r.json()
        ids["rfc_message_id"] = rfc_id
        self.delivered.append(UUID(ids["ticket_id"]))
        return ids

    async def deliver_raw(self, raw: bytes) -> dict[str, Any]:
        """Webhook-deliver a prepared RFC 822 message; returns the JSON ids."""
        headers = signed_headers(raw, secret=TEST_SECRET, now=FIXED_NOW)
        r = await post_raw(self.app, raw, headers)
        assert r.status_code == 200, r.text
        ids: dict[str, Any] = r.json()
        self.delivered.append(UUID(ids["ticket_id"]))
        return ids

    def deps(
        self,
        *,
        fast: FakeChatModel,
        contacts: Any | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Any = None,
    ) -> Any:
        if contacts is None:
            contacts = FakeContactLookup(contacts_for(self.address))
        elif isinstance(contacts, FakeContactLookup) and contacts.contacts == DEFAULT_CONTACTS:
            contacts.contacts = contacts_for(self.address)  # an untouched default: this env's own
        return make_deps(
            store=self.store,
            session_factory=self.factory,
            fast=fast,
            contacts=contacts,
            clock=clock,
            sleep=sleep,
        )

    def job_ctx(self, pipeline: Any, *, holder: str, **extra: Any) -> dict[str, Any]:
        """arq context of one worker: `holder` identifies it; `lease_duration` (timedelta) may
        be given in `extra`."""
        return {"session_factory": self.factory, "pipeline": pipeline, "holder": holder, **extra}

    # --- reading ----------------------------------------------------------------------------
    async def events(self, ticket_id: str | UUID, type_: str | None = None) -> list[TicketEvent]:
        stmt = select(TicketEvent).where(TicketEvent.ticket_id == UUID(str(ticket_id)))
        if type_ is not None:
            stmt = stmt.where(TicketEvent.type == type_)
        async with self.factory() as s:
            return list((await s.execute(stmt.order_by(TicketEvent.id))).scalars())

    async def ticket(self, ticket_id: str | UUID) -> Ticket:
        async with self.factory() as s:
            row = await s.get(Ticket, UUID(str(ticket_id)))
            assert row is not None
            return row

    async def message(self, message_id: str | UUID) -> Message:
        async with self.factory() as s:
            row = await s.get(Message, UUID(str(message_id)))
            assert row is not None
            return row

    async def effects(self, message_id: str | UUID) -> list[tuple[str, int]]:
        async with self.factory() as s:
            rows = await s.execute(
                text(
                    "SELECT node, seq FROM app.graph_node_effects WHERE message_id = :m"
                    " ORDER BY node, seq"
                ),
                {"m": UUID(str(message_id))},
            )
            return [(r[0], r[1]) for r in rows]

    async def lease_row(self, ticket_id: str | UUID) -> dict[str, Any] | None:
        async with self.factory() as s:
            row = (
                await s.execute(
                    text(
                        "SELECT holder, fence, expires_at, message_id"
                        " FROM app.ticket_run_leases WHERE ticket_id = :t"
                    ),
                    {"t": UUID(str(ticket_id))},
                )
            ).one_or_none()
            return None if row is None else dict(row._mapping)

    async def lease_is_free(self, ticket_id: str | UUID) -> bool:
        """No lease row, or one that has run out (release may expire the row, not delete it:
        the fence counter must survive)."""
        row = await self.lease_row(ticket_id)
        return row is None or row["expires_at"] <= utcnow()

    # --- the lock probe ---------------------------------------------------------------------
    async def probe_locks(self, ticket_id: str | UUID, message_id: str | UUID) -> LockProbe:
        """From a SECOND connection: is the message row / ticket row held by anyone, and how
        many sessions of the worker role sit `idle in transaction`?"""
        async with self.worker_engine.connect() as conn:
            held: dict[str, bool] = {}
            for table, key in (("messages", message_id), ("tickets", ticket_id)):
                try:
                    await conn.execute(
                        text(f"SELECT id FROM app.{table} WHERE id = :i FOR UPDATE NOWAIT"),
                        {"i": UUID(str(key))},
                    )
                    held[table] = False
                except DBAPIError as exc:
                    assert getattr(exc.orig, "sqlstate", None) == "55P03", exc
                    held[table] = True
                await conn.rollback()
            idle = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                        " AND usename = current_user AND state = 'idle in transaction'"
                        " AND pid <> pg_backend_pid()"
                    )
                )
            ).scalar_one()
            await conn.rollback()
        probe = LockProbe(held["messages"], held["tickets"], int(idle))
        self.probes.append(probe)
        return probe


async def wait_for(event: asyncio.Event, seconds: float = 30.0) -> None:
    await asyncio.wait_for(event.wait(), seconds)


def dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)
