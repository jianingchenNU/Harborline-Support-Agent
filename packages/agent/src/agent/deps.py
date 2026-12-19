"""Dependencies of a graph run and how nodes reach them.

`GraphDeps` is built once per process; the run's `Lease` (M5.1b) changes per run. Both travel in
the run config (`configurable`), never in the graph state. No database session crosses a node:
each node opens its own short transactions through `GraphDeps.session_factory` (a read before
its model or tool calls, then one fenced effect transaction, `record_effect`), so no row lock
and no open transaction is held while a model or a tool is called (M5.1 note, M3 gate round 1:
"do not hold row locks across model or tool calls once live models run").
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agent.contacts import ContactLookup
from agent.llm.router import ModelRouter
from agent.outbound import OutboundMail
from agent.runs.effects import node_effect
from agent.runs.lease import Lease
from agent.state import TicketState
from common.errors import NotFound
from common.storage import ObjectStore
from common.tickets.models import Message, Ticket, TicketEvent
from common.tickets.service import TICKET_CREATED, TICKET_LINKED
from common.time import BusinessCalendar

if TYPE_CHECKING:
    # type only: modules that import `agent.deps` (the model-facing nodes) do not load the caller
    from agent.tools.mcp_caller import CallTool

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
    # `call_tool(name, arguments, *, meta)` of commerce-mcp, for `agent.tools.mcp_caller`
    # (`caller_for_run`). No node uses it yet: M3 has no model-driven tool loop (M5).
    mcp_call_tool: CallTool | None = None


@dataclass(frozen=True)
class RunContext:
    deps: GraphDeps
    lease: Lease

    def session(self) -> AsyncSession:
        """A new session for a short read; close it (`async with`) before any model call."""
        return self.deps.session_factory()


def run_config(deps: GraphDeps, lease: Lease) -> RunnableConfig:
    """Config of one run: thread = the ticket (plan §4.1), the deps and this run's lease."""
    return {"configurable": {THREAD_KEY: str(lease.ticket_id), DEPS_KEY: deps, LEASE_KEY: lease}}


def run_context(config: RunnableConfig) -> RunContext:
    configurable: dict[str, Any] = config.get("configurable") or {}
    deps, lease = configurable.get(DEPS_KEY), configurable.get(LEASE_KEY)
    if not isinstance(deps, GraphDeps) or not isinstance(lease, Lease):
        raise RuntimeError("the graph run has no deps/lease in its config (use run_config)")
    return RunContext(deps=deps, lease=lease)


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
    "GraphDeps",
    "RunContext",
    "load_message",
    "load_ticket",
    "message_created_ticket",
    "record_effect",
    "run_config",
    "run_context",
]
