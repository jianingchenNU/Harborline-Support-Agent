"""Dependencies of a graph run and how nodes reach them.

`GraphDeps` is built once per process; the run's `Lease` (M5.1b) changes per run. Both travel in
the run config (`configurable`), never in the graph state. No database session crosses a node:
each node opens its own short transactions through `GraphDeps.session_factory` (a read before
its model or tool calls, then one fenced effect transaction, `record_effect`), so no row lock
and no open transaction is held while a model or a tool is called (M5.1 note, M3 gate round 1:
"do not hold row locks across model or tool calls once live models run").
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agent.contacts import ContactLookup, Sleep
from agent.llm.router import ModelRouter
from agent.outbound import OutboundMail
from agent.runs.effects import node_effect, stored_effect
from agent.runs.lease import Lease, renew
from agent.state import TicketState
from common.errors import NotFound
from common.storage import ObjectStore
from common.tickets.models import Message, Ticket, TicketEvent
from common.tickets.service import TICKET_CREATED, TICKET_LINKED
from common.time import BusinessCalendar

if TYPE_CHECKING:
    # type only: modules that import `agent.deps` (the model-facing nodes) do not load the caller
    from agent.tools.mcp_caller import CallTool
    from agent.tools.schemas import ToolSchemas
    from policy.gate import Autonomy
    from rag.embedding import Embedder
    from rag.rerank import Reranker

MESSAGE_RECEIVED = "message.received"
# Events that may stand between `ticket.created` and the creating message's `message.received`.
CREATING_PREFIX: frozenset[str] = frozenset({TICKET_LINKED})
LEASE_KEY = "lease"
DEPS_KEY = "deps"
THREAD_KEY = "thread_id"


@dataclass(frozen=True)
class GraphDeps:
    object_store: ObjectStore
    models: ModelRouter
    outbound: OutboundMail
    clock: Callable[[], datetime]
    contacts: ContactLookup  # buyer contact of a sender address (identify_sender)
    authserv_id: str  # authserv-id whose Authentication-Results headers are trusted
    # SLA calendar (FR-SLA-01); the worker builds it with `common.time.calendar_from_settings`
    calendar: BusinessCalendar
    # Short transactions of the nodes (M5.1b): the worker's engine; never one session per run.
    session_factory: async_sessionmaker[AsyncSession]
    # `call_tool(name, arguments, *, meta)` of commerce-mcp, for `agent.tools.mcp_caller`; the
    # SOP subgraph's `sop_call_tool` sends every model-proposed call through it (M5.2).
    mcp_call_tool: CallTool | None = None
    # Tool name -> JSON input schema of commerce-mcp's tools (what `McpToolCaller` validates
    # arguments against and what `sop_gather` offers a model). None: not known (no commerce-mcp
    # configured or reachable at start-up); an SOP that needs a tool then goes to a human
    # with `erp_unavailable`. The static fallback of `tool_schemas`.
    mcp_tool_schemas: Mapping[str, Mapping[str, Any]] | None = None
    # How `identify_sender` waits between contact-lookup retries (M5.2: 1, 2, 4 s); tests pass a
    # recorder that returns at once.
    sleep: Sleep = field(default=asyncio.sleep)
    # The worker's self-healing view of the tool schemas (M5.2 part 2a): when set, the pipeline
    # asks it once per run (`ToolSchemas.get()`, a cached answer costs no fetch) and the run uses
    # its answer; `mcp_tool_schemas` is only the fallback when it answers None.
    tool_schemas: ToolSchemas | None = None
    # Per-intent autonomy the risk gate reads (m5b-plan §4.8, M5.4f): `autonomy_for(intent)` is
    # the level of that intent. None: the SOP registry's `default_autonomy` of the intent's SOP.
    # The worker leaves it None (M7.3 binds it to the settings table); a level outside L0..L3 or
    # a callable that raises fails closed in `risk_gate` (never `auto`).
    autonomy_for: Callable[[str], Autonomy] | None = None
    # M6.1c (owner decision 3): the worker's own allowlist of actions it may send without an
    # approval request when the risk gate's outcome is `auto` (AGENT_AUTO_EXECUTE_ACTIONS,
    # checked by `check_auto_execute_actions` at start-up). Default empty: every R2/R3 action goes
    # to a request. commerce-mcp's MCP_AUTO_EXECUTE_ACTIONS is the second, independent key.
    auto_execute_actions: frozenset[str] = frozenset()
    # M6.2a: our own mail domains (OWN_MAIL_DOMAINS, demo default `harborline.example`): never a
    # look-alike themselves, and protected like a buyer's contact domain (`guards.lookalike`).
    own_domains: frozenset[str] = frozenset()
    # M6.1: the embedder and reranker of the code-run knowledge-base retrieval of `draft_reply`
    # (`agent.tools.kb_search` with the frozen `rag.retrieval.RetrievalParams()`). None: no
    # retrieval possible; a run that needs it goes to a human with `kb_unavailable`.
    kb_embedder: Embedder | None = None
    kb_reranker: Reranker | None = None
    # M6.2b: the bound of the output guard's one Haiku call (`guard_output`); a call that takes
    # longer holds the draft with `guard_unavailable` (change C).
    guard_timeout_s: float = 30.0
    # M6.3: the From address of a sent reply as `send_reply` records it in `app.messages` (the
    # worker passes SMTP_FROM, the address the SMTP adapter sends from).
    reply_from: str = "support@harborline.example"
    # M6.4 demo clock (lead ruling 2026-12-21): the real UTC clock where a value is compared with
    # the database's own time across runs (the reply rate window: `send_gate.recent_replies` and
    # `send_reply`'s `claimed_at`). None: the run clock (always, except under the fixed demo clock,
    # where the worker sets it to the real clock).
    wall_clock: Callable[[], datetime] | None = None

    def wall_now(self) -> datetime:
        """The wall clock if one is set, else the run clock."""
        return (self.wall_clock or self.clock)()


AUTO_EXECUTE_SETTING = "AGENT_AUTO_EXECUTE_ACTIONS"


def check_auto_execute_actions(names: Iterable[str]) -> frozenset[str]:
    """Start-up check of AGENT_AUTO_EXECUTE_ACTIONS: only write tools of the contract
    (`policy.sops.registry.WRITE_TOOLS`); anything else is a `ValueError` naming the setting and
    the unknown names (the worker refuses to start)."""
    from policy.sops.registry import WRITE_TOOLS

    found = frozenset(names)
    unknown = sorted(n for n in found if n not in WRITE_TOOLS)
    if unknown:
        raise ValueError(f"{AUTO_EXECUTE_SETTING} names unknown write tools {unknown!r}")
    return found


@dataclass(frozen=True)
class RunContext:
    deps: GraphDeps
    lease: Lease

    def session(self) -> AsyncSession:
        """A new session for a short read; close it (`async with`) before any model call."""
        return self.deps.session_factory()


def thread_id_of(ticket_id: UUID | str, message_id: UUID | str) -> str:
    """The LangGraph thread of one message run (m5b-plan §4.1 D1, C-1): one thread PER MESSAGE
    RUN, so a run parked at an approval never blocks the ticket's later messages."""
    return f"{ticket_id}:{message_id}"


def run_config(deps: GraphDeps, lease: Lease, *, thread_id: str | None = None) -> RunnableConfig:
    """Config of one run: thread = the message run (`thread_id_of`; a legacy M5a run passes its
    ticket thread), the deps and this run's lease."""
    thread = thread_id if thread_id is not None else thread_id_of(lease.ticket_id, lease.message_id)
    return {"configurable": {THREAD_KEY: thread, DEPS_KEY: deps, LEASE_KEY: lease}}


def run_context(config: RunnableConfig) -> RunContext:
    configurable: dict[str, Any] = config.get("configurable") or {}
    deps, lease = configurable.get(DEPS_KEY), configurable.get(LEASE_KEY)
    if not isinstance(deps, GraphDeps) or not isinstance(lease, Lease):
        raise RuntimeError("the graph run has no deps/lease in its config (use run_config)")
    return RunContext(deps=deps, lease=lease)


async def replayed_effect(ctx: RunContext, node: str, *, seq: int = 0) -> dict[str, Any] | None:
    """Start of every node (M5.1b): renew the run's lease, then return the effect recorded for
    (message, node, seq), if any. Read BEFORE the node can call a model or a tool; both are
    short transactions of their own."""
    factory = ctx.deps.session_factory
    await renew(factory, ctx.lease, now=ctx.deps.clock())
    return await stored_effect(factory, ctx.lease, node=node, seq=seq)


async def keep_lease(ctx: RunContext) -> None:
    """Renew the run's lease inside a node, before each of several slow calls (gate fix 1, F4):
    renewing only at node start is not enough when a node makes many model, translation or
    extraction calls whose sum can outlast the lease. Raises `LeaseLost` when the lease is no
    longer this run's (taken over, or expired): callers must let it propagate, never treat it
    as a failed call. One short transaction of its own; never called with a transaction open."""
    await renew(ctx.deps.session_factory, ctx.lease, now=ctx.deps.clock())


async def record_effect(
    ctx: RunContext,
    node: str,
    write: Callable[[AsyncSession], Awaitable[dict[str, Any]]],
    *,
    seq: int = 0,
) -> dict[str, Any]:
    """Run `write(session)` in the node's fenced effect transaction and return its update.

    `write` makes the node's row changes and returns the node's state update; both commit
    together with the effect row, or not at all (`LeaseLost`). An effect recorded earlier for
    (message, node, seq) is returned instead and `write` is not called. `write` must not call a
    model or a tool: the lease row (and any row it locks) stays locked until it returns.
    """
    async with node_effect(
        ctx.deps.session_factory, ctx.lease, node=node, seq=seq, clock=ctx.deps.clock
    ) as eff:
        if eff.stored is not None:
            return eff.stored
        update = await write(eff.session)
        eff.update = update
    return update


async def record_update(
    ctx: RunContext, node: str, update: dict[str, Any], *, seq: int = 0
) -> dict[str, Any]:
    """Record a node effect that changes no row: only the state update is stored (fenced)."""

    async def write(session: AsyncSession) -> dict[str, Any]:
        return update

    return await record_effect(ctx, node, write, seq=seq)


async def load_message(session: AsyncSession, state: TicketState) -> Message:
    message = await session.get(Message, UUID(state["message_id"]))
    if message is None:
        raise NotFound("message of the run does not exist")
    return message


async def load_ticket(session: AsyncSession, state: TicketState) -> Ticket:
    ticket = await session.get(Ticket, UUID(state["ticket_id"]))
    if ticket is None:
        raise NotFound("ticket of the run does not exist")
    return ticket


async def message_created_ticket(session: AsyncSession, ticket: Ticket, message: Message) -> bool:
    """True when `message` is the one whose arrival created `ticket`.

    Rule (M5.1c): the ticket's events, in order, are `ticket.created`, then only
    `ticket.linked` may come before the FIRST `message.received`, and that event names this
    message. Any other event before it means "not the creator". The webhook (new or linked
    ticket) and the worker's move to a new linked ticket (`agent.runs.move`) write these events
    in one transaction (`common.tickets.service.open_linked_ticket`, then `message.received`),
    and no other transaction can write on a ticket that is not committed yet. Read from the
    append-only trail, so a later message that is processed first is still a reply.
    """
    stmt = (
        select(TicketEvent.type, TicketEvent.payload)
        .where(TicketEvent.ticket_id == ticket.id)
        .order_by(TicketEvent.id)
        .limit(len(CREATING_PREFIX) + 2)
    )
    rows = (await session.execute(stmt)).all()
    if not rows or rows[0][0] != TICKET_CREATED:
        return False
    for type_, payload in rows[1:]:
        if type_ == MESSAGE_RECEIVED:
            return payload.get("message_id") == str(message.id)
        if type_ not in CREATING_PREFIX:
            return False
    return False


__all__ = [
    "AUTO_EXECUTE_SETTING",
    "GraphDeps",
    "RunContext",
    "check_auto_execute_actions",
    "keep_lease",
    "load_message",
    "load_ticket",
    "message_created_ticket",
    "record_effect",
    "record_update",
    "replayed_effect",
    "run_config",
    "run_context",
    "thread_id_of",
]
