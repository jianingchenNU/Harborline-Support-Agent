"""arq worker definition. Run with `python -m worker`.

The inbound job runs `agent.pipeline` (the ticket graph, durable since M5.1b) for one stored
message. Models come from `build_runtime_router` (`MODEL_MODE`): none by default, replay of
committed cassettes (`CASSETTE_DIR`; a missing directory stops the worker at start-up), or
ledger-metered live models only with RUNTIME_LIVE_MODELS=true and RUNTIME_LEDGER_PATH (M5.0b).
The outbound port is the SMTP adapter when SMTP_HOST is set (M6.3, `build_outbound`; compose
points the worker at Mailpit) and refuses every send otherwise (fail closed). The sender's
contact is looked up through commerce-mcp (`MCP_URL`, `MCP_SERVICE_TOKEN`); without them the lookup
is `Unavailable` and the message goes to a human. The same HTTP caller is given to the graph
as `GraphDeps.mcp_call_tool` for `agent.tools.mcp_caller` (the only builder of `_meta`): the SOP
subgraph sends its model-proposed read calls through it (M5.2). The tools' input schemas are
read from commerce-mcp at start-up through `GraphDeps.tool_schemas` (`ToolSchemas`, M5.2 part
2a); when commerce-mcp is not reachable then, a later job reads them again before its run (no
restart needed), and an SOP that needs a tool goes to a human with `erp_unavailable` only while
commerce-mcp is still down at job time.

Start-up (M5.1b, plan §12): the checkpointer is an `AsyncPostgresSaver` on a psycopg pool of
the worker role `app_worker` (`CHECKPOINT_DATABASE_URL`, schema `lg_checkpoints` through
`search_path`, autocommit, no prepared statements, dict rows); the worker refuses to start
without it. Ticket and message rows go through the SQLAlchemy engine of `DATABASE_URL`.
"""

from __future__ import annotations

import asyncio
import os
import socket
from base64 import b64encode
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, ClassVar
from uuid import UUID

from arq.connections import RedisSettings
from arq.constants import result_key_prefix
from arq.cron import cron
from arq.worker import Retry
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agent.approvals import (
    AWAITING,
    CLOSED,
    DECIDED,
    RequestRef,
    latest_of_message,
    read_effective,
)
from agent.contacts import McpContactLookup
from agent.deps import GraphDeps, check_auto_execute_actions
from agent.drafting.guard_model import ROLE as GUARD_ROLE
from agent.drafting.guard_model import reply_text_guard
from agent.drafting.text_check import answer_check
from agent.llm.metered import calls_for_ticket
from agent.llm.router import ModelRouter, build_runtime_router
from agent.outbound import OutboundMail, RefusingOutboundMail
from agent.outbound_smtp import SmtpOutboundMail
from agent.pipeline import ThreadBusy, build_pipeline
from agent.runs.effects import fenced_transaction
from agent.runs.lease import LEASE_DURATION, Lease, LeaseLost, acquire, live_until, release
from agent.runs.move import move_if_routed
from agent.tools.mcp_http import McpHttpToolCaller, TracedToolCaller
from agent.tools.schemas import ToolSchemas
from common import tracing
from common.approvals.models import DraftSuggestion, ReplyDraft
from common.clock import DEMO_DATABASE, resolve_clock
from common.config import Settings, get_settings
from common.db import create_engine, make_session_factory
from common.logging import get_logger
from common.storage import S3ObjectStore
from common.telemetry import setup_telemetry
from common.tickets.models import Message, TicketRunLease
from common.time import calendar_from_settings, utcnow
from rag.embedding import Embedder, TeiEmbedder
from rag.rerank import Reranker, TeiReranker
from rag.search_cache import KbCache, StoredEmbedder, StoredReranker
from worker import sender
from worker.release import send_released
from worker.sla import approval_sla_tick
from worker.suggest import write_suggestion
from worker.sweeper import sweep

INBOUND_JOB_PREFIX = "inbound:"  # api.inbound.inbound_job_id
RESUME_JOB = "resume_approval"
RESUME_JOB_PREFIX = "resume:"  # m5b-plan §4.3: the API enqueues `resume:<approval_id>`
RELEASE_JOB_PREFIX = "release:"  # M7.B6: the API enqueues `release:<draft_id>`
SUGGEST_JOB_PREFIX = "suggest:"  # M8.0b: the API enqueues `suggest:<request id>`
FORGOTTEN_PREFIXES = (
    INBOUND_JOB_PREFIX,
    RESUME_JOB_PREFIX,
    RELEASE_JOB_PREFIX,
    SUGGEST_JOB_PREFIX,
)
CHECKPOINT_SCHEMA = "lg_checkpoints"
# Holder name of this process's runs when the context names none (one per process; a live
# lease blocks every other run, also one of the same process, so the name need not be unique
# per job; the fence tells runs apart).
PROCESS_HOLDER = f"{socket.gethostname()}:{os.getpid()}"
# How long a job waits before it tries again: at least 1 s, at most one lease past the expiry
# of a lease held by another run; a fixed wait while another message's run is pending.
MIN_DEFER = timedelta(seconds=1)
THREAD_BUSY_DEFER = timedelta(seconds=30)
# After a failure of `release_reply`: long enough for a short database outage to end
RELEASE_RETRY_DEFER = timedelta(seconds=15)
# The two cron jobs keep their result: arq refuses a second run of the same minute while it exists
CRON_KEEP_RESULT_S = 3600

_log = get_logger(__name__)

# The pipeline's return value (agent.pipeline.RunResult): its `outcome` tells a run that parked
# at an approval ("parked") from one that ended ("processed", the default when it has none).
Pipeline = Callable[[UUID, Lease], Awaitable[object]]
SessionFactory = async_sessionmaker[AsyncSession]


def build_redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(get_settings().valkey_url.get_secret_value())


async def ping(ctx: dict[str, Any]) -> str:
    """Smoke-test job: proves enqueue → run → result through Valkey."""
    return "pong"


async def _message(
    factory: SessionFactory, message_id: UUID
) -> tuple[UUID, datetime | None] | None:
    """(ticket id, processed_at) of the message, read in a short transaction."""
    async with factory() as session:
        stmt = select(Message.ticket_id, Message.processed_at).where(Message.id == message_id)
        row = (await session.execute(stmt)).one_or_none()
        await session.rollback()
    return None if row is None else (row[0], row[1])


async def _foreign_lease_defer(
    factory: SessionFactory, ticket_id: UUID, *, now: datetime, duration: timedelta
) -> timedelta:
    expires_at = await live_until(factory, ticket_id)
    wait = (expires_at - now) if expires_at is not None else MIN_DEFER
    return min(max(wait + MIN_DEFER, MIN_DEFER), duration + MIN_DEFER)


async def process_inbound_message(ctx: dict[str, Any], message_id: str) -> str:
    """Run the inbound pipeline for one stored message, at most once per message.

    Owner ruling B (2026-12-18): "Lease with fencing. Renewing the lease at node start is not
    enough: a model call can outlast the lease, and a second worker then runs the same ticket.
    Every node-effect transaction verifies that the lease is still held by this run (holder and
    a fencing counter) and aborts without writing if not." M5.1 note (M3 gate round 1): "do not
    hold row locks across model or tool calls once live models run".

    No row is locked for the run: the job takes the ticket's fenced lease (`agent.runs.lease`),
    hands the pipeline the message id and the lease, and sets `processed_at` afterwards in a
    short transaction that commits only while the lease holds. Results:
    - "unknown" / "already_processed": nothing to do (also when found after taking the lease);
    - "processed": the run finished and `processed_at` is set;
    - "parked": the run stopped at `await_approval` (M5.4c); `processed_at` stays NULL;
    - "awaiting_approval" / "resume_enqueued": the message's run is parked at a request that
      awaits a decision (nothing is run) / that is decided (its resume job is enqueued);
    - "lease_lost": this run lost its lease (another worker took the ticket over); nothing of
      the run's later work was written and the job ends quietly.
    It raises `arq.worker.Retry(defer=...)` while another run's lease is live or another message
    of the ticket has a started, unfinished and unparked run (m5b-plan §4.1 D1), and when the
    run's lease expired without anyone taking it (gate fix 1, F4: the redelivered job resumes
    the run); when the pipeline raises, the lease is released and the error re-raised (the
    message stays unprocessed).

    M5.1c, owner note 1 (ruling 2026-12-17): "no inbound buyer message may end without an
    effect on a ticket or a flag a human can see; this covers the reply that arrives while its
    ticket is being closed". Owner note 3: "Move such a message to a new linked ticket in the
    worker, as the webhook does for closed tickets". Under the lease, before the run, a
    non-automatic message whose ticket is now closed (or resolved more than 14 days ago) is
    moved to a new linked ticket in one short fenced transaction (`agent.runs.move`, with the
    webhook's `routes_to_new_ticket` and `open_linked_ticket`); the old lease is released and
    the run takes the new ticket's lease (`Retry` if another run holds it: the redelivered job
    finds the message on the new ticket and does not move it again).
    """
    factory: SessionFactory = ctx["session_factory"]
    pipeline: Pipeline = ctx["pipeline"]
    holder: str = ctx.get("holder") or PROCESS_HOLDER
    duration: timedelta = ctx.get("lease_duration") or LEASE_DURATION
    clock: Callable[[], datetime] = ctx.get("clock") or utcnow
    mid = UUID(message_id)

    found = await _message(factory, mid)
    if found is None:
        return "unknown"
    ticket_id, processed_at = found
    if processed_at is not None:
        return "already_processed"
    parked = await _parked(factory, mid)
    if parked is not None:
        return await _parked_result(ctx, parked)
    lease = await _lease(factory, ticket_id, mid, holder=holder, now=clock(), duration=duration)
    try:
        again = await _message(factory, mid)  # another run may have finished it meanwhile
        if again is None or again[1] is not None:
            await release(factory, lease, now=clock())
            return "already_processed" if again is not None else "unknown"
        moved_to = await move_if_routed(factory, lease, clock=clock)
    except LeaseLost:
        return await _lease_lost(factory, lease, clock=clock)
    except BaseException:
        await release(factory, lease, now=clock())
        raise
    if moved_to is not None:
        # The message now belongs to a new linked ticket (M5.1c): its run holds THAT ticket's
        # lease and runs on its thread. A redelivered job finds the message there.
        await release(factory, lease, now=clock())
        lease = await _lease(factory, moved_to, mid, holder=holder, now=clock(), duration=duration)
    return await _run(factory, pipeline, lease, mid, clock=clock)


async def _parked(factory: SessionFactory, message_id: UUID) -> RequestRef | None:
    """The message's latest request when its run waits on it: awaiting a decision, or decided
    and not closed yet (the resume job has not run)."""
    async with factory() as session:
        ref = await latest_of_message(session, message_id)
        await session.rollback()
    if ref is None or ref.status not in {AWAITING, *DECIDED}:
        return None
    return ref


async def _parked_result(ctx: dict[str, Any], ref: RequestRef) -> str:
    """m5b-plan §4.3: an inbound job of a parked message does not invoke the graph (with `None`
    it would only re-raise the interrupt, R-1): a request awaiting a decision →
    "awaiting_approval"; a decided one → its resume job is enqueued, "resume_enqueued"."""
    if ref.status == AWAITING:
        return "awaiting_approval"
    await ctx["redis"].enqueue_job(RESUME_JOB, str(ref.id), _job_id=f"{RESUME_JOB_PREFIX}{ref.id}")
    return "resume_enqueued"


async def resume_approval(ctx: dict[str, Any], approval_id: str) -> str:
    """Resume the run parked at a decided approval request (m5b-plan §4.3; M5.4c).

    Enqueued by the API as `resume:<approval_id>` after a decision (approve with the last key,
    reject, takeover). Results: "unknown" (no such request), "not_decided" (still awaiting a
    decision: a no-op), "closed" (the worker already closed it: a no-op), "superseded" (the run
    waits on ANOTHER request of the message: a no-op), "already_resumed" (the message is
    processed), "processed" (the run reached its end; `processed_at` set fenced), "parked" (it
    parked again at a new round's request) and "lease_lost". `Retry` while another run holds the
    ticket's lease, as the inbound job (max_tries 20).
    """
    factory: SessionFactory = ctx["session_factory"]
    pipeline: Any = ctx["pipeline"]
    holder: str = ctx.get("holder") or PROCESS_HOLDER
    duration: timedelta = ctx.get("lease_duration") or LEASE_DURATION
    clock: Callable[[], datetime] = ctx.get("clock") or utcnow
    try:
        aid = UUID(approval_id)
    except ValueError:
        return "unknown"
    ref = await read_effective(factory, aid)
    if ref is None:
        return "unknown"
    if ref.status == AWAITING:
        return "not_decided"
    if ref.status in CLOSED:
        # a closed request whose run has ended is a no-op; one whose run stopped after the
        # closure committed (a crash before the checkpoint, C5/C6, or before a new round's
        # request) still has to finish its run
        found = await _message(factory, ref.message_id)
        if found is None or found[1] is not None:
            return "closed"
    lease = await _lease(
        factory, ref.ticket_id, ref.message_id, holder=holder, now=clock(), duration=duration
    )
    try:
        with _work_on(lease.ticket_id, lease.message_id, "ticket.resume"):
            result = await pipeline.resume(aid, lease)
        outcome = str(getattr(result, "outcome", "processed"))
        if outcome == "processed":
            await _set_processed(factory, lease, ref.message_id, clock=clock)
    except LeaseLost:
        return await _lease_lost(factory, lease, clock=clock)
    except BaseException:
        await release(factory, lease, now=clock())
        raise
    await release(factory, lease, now=clock())
    return outcome


async def release_reply(ctx: dict[str, Any], draft_id: str) -> str:
    """Send a reply that a person released (M7.B6; `worker.release`), at most once.

    Enqueued by the API as `release:<draft_id>`, again when the release is repeated. Runs under the
    ticket's lease, so never beside a graph run or another send of the ticket: `Retry` while
    another run holds it. Results: "unknown" (no such draft) and those of
    `worker.release.send_released`.

    Every failure but the mail server's refusal, a lost lease too, is a `Retry` (M7 gate round 1).
    Before the claim nothing was sent, and the next run sends. After the claim the mail may have
    gone out: the next run finds the row `sending`, flags the ticket `reply_uncertain` and sends
    nothing. The log names the exception class only.
    """
    try:
        return await _release_reply(ctx, draft_id)
    except Retry:
        raise
    except Exception as err:
        _log.warning("release_reply_retry", draft_id=draft_id, error=type(err).__name__)
        raise Retry(defer=RELEASE_RETRY_DEFER) from None


async def _release_reply(ctx: dict[str, Any], draft_id: str) -> str:
    factory: SessionFactory = ctx["session_factory"]
    holder: str = ctx.get("holder") or PROCESS_HOLDER
    duration: timedelta = ctx.get("lease_duration") or LEASE_DURATION
    clock: Callable[[], datetime] = ctx.get("clock") or utcnow
    try:
        did = UUID(draft_id)
    except ValueError:
        return "unknown"
    async with factory() as session:
        stmt = select(ReplyDraft.ticket_id, ReplyDraft.message_id).where(ReplyDraft.id == did)
        found = (await session.execute(stmt)).one_or_none()
        await session.rollback()
    if found is None:
        return "unknown"
    lease = await _lease(factory, found[0], found[1], holder=holder, now=clock(), duration=duration)
    try:
        outcome = await send_released(
            factory,
            ctx["outbound"],
            lease,
            did,
            clock=clock,
            wall_now=ctx.get("wall_clock") or clock,
            reply_from=ctx["reply_from"],
        )
    except BaseException:
        await release(factory, lease, now=clock())
        raise
    await release(factory, lease, now=clock())
    return outcome


async def write_draft_suggestion(ctx: dict[str, Any], request_id: str) -> str:
    """Write the draft a person asked for (M8.0b; `worker.suggest`). No lease, no retry: a request
    whose job died is ended by the API, and the person asks again."""
    try:
        rid = UUID(request_id)
    except ValueError:
        return "unknown"
    deps: GraphDeps = ctx["deps"]
    async with deps.session_factory() as session:
        found = await session.execute(
            select(DraftSuggestion.ticket_id, DraftSuggestion.message_id).where(
                DraftSuggestion.id == rid
            )
        )
        ids = found.one_or_none()
        await session.rollback()
    if ids is None:
        return "unknown"
    with _work_on(ids.ticket_id, ids.message_id, "ticket.draft"):
        return await write_suggestion(deps, rid)


@contextmanager
def _work_on(ticket_id: UUID, message_id: UUID, name: str) -> Generator[None]:
    """The model calls inside count for the ticket (M8.1) and belong to the message's trace."""
    with calls_for_ticket(str(ticket_id)), tracing.message_trace(ticket_id, message_id, name):
        yield


async def check_reply_text(ctx: dict[str, Any], check_id: str) -> str:
    """The model's advice on a person's text, for the API that waits for it (M8.1;
    `agent.drafting.text_check`). Queued in live mode only."""
    deps: GraphDeps = ctx["deps"]
    guard = reply_text_guard(
        lambda: deps.models.get(GUARD_ROLE), timeout_s=deps.guard_timeout_s, clock=deps.clock
    )
    return await answer_check(ctx["redis"], check_id, guard)


async def check_sender_again(
    ctx: dict[str, Any], answer_key: str, message_id: str, user_id: str
) -> str:
    """A person asked for a new check of a sender (M8.9; `worker.sender`)."""
    reasons = await sender.check_again(ctx["deps"], UUID(message_id), UUID(user_id))
    await sender.answer(ctx["redis"], answer_key, reasons)
    return "not_checked" if reasons is None else "unverified" if reasons else "verified"


async def _set_processed(
    factory: SessionFactory, lease: Lease, mid: UUID, *, clock: Callable[[], datetime]
) -> None:
    """`processed_at`, fenced: only when the run reached its END (N9)."""
    async with fenced_transaction(factory, lease, clock=clock) as session:
        message = await session.get(Message, mid)
        if message is not None and message.processed_at is None:
            message.processed_at = clock()


async def _lease(
    factory: SessionFactory,
    ticket_id: UUID,
    message_id: UUID,
    *,
    holder: str,
    now: datetime,
    duration: timedelta,
) -> Lease:
    """The ticket's lease, or `Retry` deferred past the expiry of another run's live lease."""
    lease = await acquire(
        factory,
        ticket_id=ticket_id,
        message_id=message_id,
        holder=holder,
        now=now,
        duration=duration,
    )
    if lease is None:
        raise Retry(
            defer=await _foreign_lease_defer(factory, ticket_id, now=now, duration=duration)
        )
    return lease


async def taken_over(factory: SessionFactory, lease: Lease) -> bool:
    """True when another run took the ticket's lease (the row names another holder or fence);
    False when the row is still this run's (expired) or gone. Read without a lock."""
    async with factory() as session:
        stmt = select(TicketRunLease.holder, TicketRunLease.fence).where(
            TicketRunLease.ticket_id == lease.ticket_id
        )
        row = (await session.execute(stmt)).one_or_none()
        await session.rollback()
    return row is not None and (row[0] != lease.holder or row[1] != lease.fence)


async def _lease_lost(
    factory: SessionFactory, lease: Lease, *, clock: Callable[[], datetime]
) -> str:
    """End of a run that raised `LeaseLost` (gate fix 1, F4): "lease_lost" when another run took
    the ticket over (it does the work); `Retry` when the lease merely expired and nobody took
    it, so the message is redelivered and completes instead of staying unprocessed."""
    await release(factory, lease, now=clock())  # fenced: a no-op when taken over
    if await taken_over(factory, lease):
        return "lease_lost"
    _log.warning("lease_expired_retry", ticket_id=str(lease.ticket_id), fence=lease.fence)
    raise Retry(defer=MIN_DEFER)


async def _run(
    factory: SessionFactory,
    pipeline: Pipeline,
    lease: Lease,
    mid: UUID,
    *,
    clock: Callable[[], datetime],
) -> str:
    """Run the pipeline under `lease`, set `processed_at` fenced when the run ended (not when it
    parked at an approval: "parked"), release the lease."""
    try:
        with _work_on(lease.ticket_id, lease.message_id, "ticket.run"):
            result = await pipeline(mid, lease)
        outcome = str(getattr(result, "outcome", "processed"))
        if outcome != "parked":  # N9: a parked run leaves `processed_at` NULL
            outcome = "processed"
            await _set_processed(factory, lease, mid, clock=clock)
    except LeaseLost:
        return await _lease_lost(factory, lease, clock=clock)
    except ThreadBusy:
        await release(factory, lease, now=clock())
        raise Retry(defer=THREAD_BUSY_DEFER) from None
    except BaseException:
        await release(factory, lease, now=clock())
        raise
    await release(factory, lease, now=clock())
    return outcome


async def read_tool_schemas(caller: McpHttpToolCaller) -> dict[str, dict[str, Any]] | None:
    """commerce-mcp's tool schemas, or None when it is not configured or does not answer."""
    try:
        return await caller.list_tool_schemas()
    except Exception as err:
        _log.warning("mcp_tool_schemas_unavailable", error=type(err).__name__)
        return None


def build_outbound(settings: Settings) -> OutboundMail:
    """M6.3: the one outbound port of the worker process: the SMTP adapter when SMTP_HOST is
    set, else the refusing port (fail closed: nothing can send)."""
    if settings.smtp_host:
        return SmtpOutboundMail(settings.smtp_host, settings.smtp_port, settings.smtp_from)
    return RefusingOutboundMail()


async def on_startup(ctx: dict[str, Any]) -> None:
    await start(ctx, get_settings())


async def start(
    ctx: dict[str, Any],
    settings: Settings,
    *,
    models: ModelRouter | Any = None,
    clock: Callable[[], datetime] | None = None,
    wall_clock: Callable[[], datetime] | None = None,
    search: tuple[Embedder, Reranker] | None = None,
) -> None:
    """Everything the worker's start-up does after reading its settings (M6.4: also run on the
    host by the demo recorder, `evals.demo.record`). `models=None` → `build_runtime_router`,
    `clock=None` → `resolve_clock` (the service's own rules); an override replaces only that
    field of `GraphDeps` (and the jobs' `ctx["clock"]`); the caller owns an override clock.
    `wall_clock` (`GraphDeps.wall_clock`, the reply rate window): None → the real UTC clock when
    the settings fix the clock (`settings.fixed_now`), else none (the run clock); the demo
    recorder, which fixes the clock itself, passes the real clock. `search`: the two search
    models, for the recorder; None → `build_search`."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg_pool import AsyncConnectionPool

    if settings.approval_signing_key_file is not None:
        # m5b-plan §9 (T-SEC-2): the signing key is readable by the api only; a worker that can
        # see its setting refuses to start before it opens anything.
        raise RuntimeError(
            "APPROVAL_SIGNING_KEY_FILE is set in the worker environment: the approval signing key "
            "belongs to the api only; the worker refuses to start"
        )
    if settings.checkpoint_database_url is None:
        raise RuntimeError(
            "CHECKPOINT_DATABASE_URL is not set: the worker needs the checkpointer (M5.1)"
        )
    if models is None and settings.model_mode == "live" and not settings.live_demo:
        # M8.1 (owner 2026-12-24): live calls from a service only in `make demo-live`
        raise RuntimeError(
            "MODEL_MODE=live is allowed only with ERP_ADAPTER=fake and the database "
            f"{DEMO_DATABASE}; the worker refuses to start"
        )
    # M6.4: the service clock; a fixed demo clock (common.clock) only with replay models and the
    # fake ERP, refused before anything is opened (common.clock)
    if clock is None:
        clock = resolve_clock(
            settings.fixed_now,
            model_mode=settings.model_mode,
            erp_adapter=settings.erp_adapter,
            offset_seconds=settings.clock_offset_seconds,
            database=settings.database,
        )
    if wall_clock is None and settings.demo_clock:
        wall_clock = utcnow  # M6.4: the rate window stays on the database's (real) time
    # M6.1c: the worker's own auto-execute allowlist; an unknown name stops the start-up
    auto_execute = check_auto_execute_actions(settings.agent_auto_execute_actions)
    _log.info("agent_auto_execute_actions", actions=sorted(auto_execute))
    conninfo = make_conninfo(
        settings.checkpoint_database_url.get_secret_value(),
        options=f"-csearch_path={CHECKPOINT_SCHEMA}",
    )
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=False,
    )
    await pool.open()
    ctx["checkpoint_pool"] = pool
    ctx["clock"] = clock  # the jobs' clock (leases, processed_at)
    ctx["wall_clock"] = wall_clock  # the SLA job's claims and rate window, as GraphDeps.wall_clock
    engine = create_engine(settings.database_url.get_secret_value())
    ctx["engine"] = engine
    session_factory = make_session_factory(engine, clock=clock)
    ctx["session_factory"] = session_factory
    start_tracing(ctx, settings)
    mcp_call_tool = McpHttpToolCaller(settings.mcp_url, settings.mcp_service_token)

    async def fetch_tool_schemas() -> dict[str, dict[str, Any]] | None:
        return await read_tool_schemas(mcp_call_tool)

    tool_schemas = ToolSchemas(fetch_tool_schemas)
    await tool_schemas.get()  # the start-up read; None when commerce-mcp does not answer now
    # The one outbound port of the process: the graph's and the approval SLA cron's (M5.6).
    outbound = build_outbound(settings)
    ctx["outbound"] = outbound
    ctx["reply_from"] = settings.smtp_from  # M7.B6: the From address of a released reply
    _log.info("outbound_mail", adapter=type(outbound).__name__)
    # M5.6: the SLA cron is registered always, but runs only when enabled (default off).
    ctx["approval_sla_enabled"] = settings.approval_sla_cron_enabled
    _log.info("approval_sla_cron", enabled=settings.approval_sla_cron_enabled)
    # M5.7: the sweeper is registered always, but runs only when enabled (default off).
    ctx["sweeper_enabled"] = settings.sweeper_enabled
    _log.info("sweeper_cron", enabled=settings.sweeper_enabled)
    # M6.1: the drafter's code-run retrieval (TEI, the M4 models); none when unset, and then a
    # draft that needs the knowledge base goes to a human (`kb_unavailable`)
    kb_embedder, kb_reranker = search or build_search(settings)
    _log.info("drafter_retrieval", enabled=kb_embedder is not None and kb_reranker is not None)
    deps = GraphDeps(
        object_store=S3ObjectStore.from_settings(settings),
        models=models
        if models is not None
        else build_runtime_router(settings, cassette_root=settings.cassette_dir),
        outbound=outbound,
        clock=clock,
        wall_clock=wall_clock,
        contacts=McpContactLookup(TracedToolCaller(mcp_call_tool)),
        authserv_id=settings.email_authserv_id,
        calendar=calendar_from_settings(settings),
        session_factory=session_factory,
        mcp_call_tool=mcp_call_tool,
        tool_schemas=tool_schemas,
        # m5b-plan §4.8: the SOP registry's default autonomy per intent; DB overrides are M7.3
        autonomy_for=None,
        # M6.1c: the worker's own allowlist (AGENT_AUTO_EXECUTE_ACTIONS, default empty)
        auto_execute_actions=auto_execute,
        # M6.2a: our own mail domains, protected by the look-alike check (OWN_MAIL_DOMAINS)
        own_domains=settings.own_mail_domains,
        kb_embedder=kb_embedder,
        kb_reranker=kb_reranker,
        # M6.3: the From address recorded for a sent reply (the SMTP adapter's)
        reply_from=settings.smtp_from,
    )
    ctx["deps"] = deps  # M8.0b: what the job of a requested draft reads and calls
    ctx["pipeline"] = build_pipeline(
        deps,
        checkpointer=AsyncPostgresSaver(pool),  # pyright: ignore[reportArgumentType]
    )


def build_search(settings: Settings) -> tuple[Embedder | None, Reranker | None]:
    """The two search models, or the stored searches of the public demo in their place (M9.1)."""
    if settings.kb_search_cache_dir is not None:
        stored = KbCache.load(settings.kb_search_cache_dir)
        return StoredEmbedder(stored), StoredReranker(stored)
    return (
        TeiEmbedder(settings.tei_embed_url, settings.embedding_model)
        if settings.tei_embed_url
        else None,
        TeiReranker(settings.tei_rerank_url, settings.rerank_model)
        if settings.tei_rerank_url
        else None,
    )


def start_tracing(ctx: dict[str, Any], settings: Settings) -> None:
    """M8.2: off unless OTEL_EXPORTER is set (infra/compose.obs.yml sends to Langfuse)."""
    if settings.otel_exporter == "none":
        return
    headers = {"x-langfuse-ingestion-version": "4"}
    if settings.langfuse_public_key and settings.langfuse_secret_key:
        pair = f"{settings.langfuse_public_key}:{settings.langfuse_secret_key.get_secret_value()}"
        headers["Authorization"] = f"Basic {b64encode(pair.encode()).decode()}"
    provider = setup_telemetry(
        "worker",
        settings.otel_exporter,
        endpoint=settings.otel_exporter_otlp_endpoint,
        headers=headers,
        redactor=tracing.allowed_only,
        id_generator=tracing.MessageTraceIds(),
    )
    tracing.use(provider)
    ctx["telemetry"] = provider


async def on_shutdown(ctx: dict[str, Any]) -> None:
    telemetry = ctx.get("telemetry")
    if telemetry is not None:
        await asyncio.to_thread(telemetry.shutdown)
    engine = ctx.get("engine")
    if engine is not None:
        await engine.dispose()
    pool = ctx.get("checkpoint_pool")
    if pool is not None:
        await pool.close()


async def forget_inbound_result(ctx: dict[str, Any]) -> None:
    """Drop the stored result of an inbound job right after it ended.

    Since M7 gate round 1 this worker keeps no result of these jobs (`WorkerSettings.keep_result`;
    arq does not call this hook for a job it gives up on). The hook stays for a result that an
    older worker left under the same id.

    arq refuses to enqueue a job id while its result exists (kept 1 h by default). Without this
    a redelivery of a message whose job FAILED would be answered 200 but queue nothing. The
    exactly-once guard is `messages.processed_at`, not the job id. The same holds for the
    resume job (`resume:<approval_id>`, m5b-plan §4.3 S13): a re-enqueue after a finished resume
    job must run (the guards are the request's effective status and `processed_at`).
    And for `release:<draft_id>` (M7.B6): "Release again" must run (the guard is the mail row).
    """
    job_id = str(ctx.get("job_id", ""))
    if job_id.startswith(FORGOTTEN_PREFIXES):
        await ctx["redis"].delete(result_key_prefix + job_id)


class WorkerSettings:
    functions: ClassVar[list[Any]] = [
        ping,
        process_inbound_message,
        resume_approval,
        release_reply,
        write_draft_suggestion,
        check_reply_text,
        check_sender_again,
    ]
    on_startup = on_startup
    on_shutdown = on_shutdown
    after_job_end = forget_inbound_result
    # m5b-plan §7.1 (ARQ1, ARQ3): every minute and at start-up, never retried (the next minute
    # is the retry); each step is guarded by its own marker row, not by arq's dedupe.
    cron_jobs: ClassVar[list[Any]] = [
        cron(
            approval_sla_tick,
            name="approval_sla",
            minute=set(range(60)),
            run_at_startup=True,
            unique=True,
            max_tries=1,
            timeout=50,
            keep_result=CRON_KEEP_RESULT_S,
        ),
        # m5b-plan §8 (ARQ1, ARQ2): every five minutes and at start-up, never retried; the
        # sweep's own job ids carry the round / a time bucket, the row locks make it once.
        cron(
            sweep,
            name="sweeper",
            minute=set(range(0, 60, 5)),
            run_at_startup=True,
            unique=True,
            max_tries=1,
            keep_result=CRON_KEEP_RESULT_S,
        ),
    ]
    health_check_interval: ClassVar[int] = 30  # seconds; `python -m worker --check` reads it
    # A deferred job (`Retry`) counts as a try: 20 tries cover a dead run's 5-minute lease and
    # a pending run of another message (30 s per wait).
    max_tries: ClassVar[int] = 20
    # No result is kept, also not that of a job arq gives up on (its tries used up, an unknown
    # function): a kept result blocks the job id, and "Release again" would queue nothing.
    keep_result: ClassVar[int] = 0
    # redis_settings is injected at start-up (worker.__main__) so importing needs no config.
