"""Dependencies of a graph run and how nodes reach them.

`GraphDeps` is built once per process. The database session belongs to the worker job's
transaction and changes per run. Both travel in the run config (`configurable`), never in the
graph state.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.contacts import ContactLookup
from agent.llm.router import ModelRouter
from agent.outbound import OutboundMail
from agent.state import TicketState
from common.errors import NotFound
from common.storage import ObjectStore
from common.tickets.models import Message, Ticket, TicketEvent
from common.time import BusinessCalendar

if TYPE_CHECKING:
    # type only: modules that import `agent.deps` (the model-facing nodes) do not load the caller
    from agent.tools.mcp_caller import CallTool

SESSION_KEY = "session"
DEPS_KEY = "deps"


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
    # `call_tool(name, arguments, *, meta)` of commerce-mcp, for `agent.tools.mcp_caller`
    # (`caller_for_run`). No node uses it yet: M3 has no model-driven tool loop (M5).
    mcp_call_tool: CallTool | None = None


@dataclass(frozen=True)
class RunContext:
    session: AsyncSession
    deps: GraphDeps


def run_config(session: AsyncSession, deps: GraphDeps) -> RunnableConfig:
    return {"configurable": {SESSION_KEY: session, DEPS_KEY: deps}}


def run_context(config: RunnableConfig) -> RunContext:
    configurable: dict[str, Any] = config.get("configurable") or {}
    session, deps = configurable.get(SESSION_KEY), configurable.get(DEPS_KEY)
    if not isinstance(session, AsyncSession) or not isinstance(deps, GraphDeps):
        raise RuntimeError("the graph run has no session/deps in its config (use run_config)")
    return RunContext(session=session, deps=deps)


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
    """True when `message` is the one whose arrival created `ticket`: the webhook wrote
    `ticket.created` and, in the same transaction, this message's `message.received` as the
    ticket's first. Read from the append-only trail, so a later message that is processed
    first is still a reply."""
    stmt = (
        select(TicketEvent.type, TicketEvent.payload)
        .where(
            TicketEvent.ticket_id == ticket.id,
            TicketEvent.type.in_(("ticket.created", "message.received")),
        )
        .order_by(TicketEvent.id)
        .limit(2)
    )
    rows = (await session.execute(stmt)).all()
    if len(rows) < 2 or rows[0][0] != "ticket.created" or rows[1][0] != "message.received":
        return False
    return rows[1][1].get("message_id") == str(message.id)


__all__ = [
    "GraphDeps",
    "RunContext",
    "load_message",
    "load_ticket",
    "message_created_ticket",
    "run_config",
    "run_context",
]
