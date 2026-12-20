"""The worker's inbound pipeline: one durable graph run per stored message (M5.1b, plan §4.1).

`build_pipeline(deps, checkpointer=...)` returns `pipeline(message_id, lease)`. The worker job
(`worker.main.process_inbound_message`) holds the ticket's fenced lease and passes it in; no
database session crosses the call: the nodes open their own short transactions and write their
effects only while the lease holds (owner ruling B, 2026-12-18; `agent.runs`).

One LangGraph thread per ticket (`thread_id` = ticket id). Every `ainvoke` uses durability
`"sync"`: a superstep's checkpoint is written before the next superstep starts, so a worker
killed mid-run resumes after the last completed node, and a node that committed its effect but
not its checkpoint finds the recorded effect when it is replayed (M5.1 carry-over: "A worker
killed mid-run resumes from the checkpoint without repeating a completed tool call").

A run is PENDING until its job has set the message's `processed_at` (the job is the unit of
completion): the thread's latest checkpoint names a message that is not processed yet. This
holds also when every node has run but the job died before `processed_at` committed, and when a
failed checkpoint write surfaced only at the end of the run (LangGraph saves a task's pending
writes in the background; only the superstep checkpoint is awaited under `"sync"`).

Per run, from the thread's latest checkpoint:
- nothing pending (new thread, or the checkpoint's message is processed) → a fresh run with
  `initial_state` (every per-run field reset, `graph_version` = `GRAPH_VERSION` read at this
  run);
- pending for THIS message, same MAJOR graph version → resumed with input `None` (nothing runs
  again if every node had finished; recorded effects answer replayed nodes);
- pending for this message under another MAJOR version (plan §4.6) → the old checkpoint is not
  resumed; a fresh run goes straight to `human_review` with reason `graph_version_incompatible`
  (the sender identity recorded by `identify_sender` for this message, if any, is kept);
- pending for ANOTHER message → `ThreadBusy` (the job defers; the pending message's own job
  resumes it).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any
from uuid import UUID

from langgraph.types import Overwrite
from sqlalchemy import select

from agent.deps import GraphDeps, run_config
from agent.graph import GRAPH_VERSION_INCOMPATIBLE, build_graph
from agent.nodes import identify_sender as identify_sender_node
from agent.runs.effects import stored_effect
from agent.runs.lease import Lease, SessionFactory
from common.tickets.models import Message

# "MAJOR.MINOR" of `ticket_graph` (plan §4.6). Raise MAJOR when a checkpoint of the old graph
# cannot be resumed by the new code (a node removed or renamed, a state field changed in
# meaning); MINOR for compatible changes. Read at each run, never cached.
GRAPH_VERSION = "1.1"  # 1.1 (M5.2): nodes run_sop and risk_gate, fields sop_results and
# proposed_actions added; nothing renamed or removed, so a 1.0 checkpoint resumes (plan §4.6).


class ThreadBusy(Exception):
    """The ticket's thread has a pending run of another message; this message must wait."""

    def __init__(self, ticket_id: UUID, pending_message_id: str | None) -> None:
        super().__init__(f"thread of ticket {ticket_id} is pending for another message")
        self.ticket_id = ticket_id
        self.pending_message_id = pending_message_id


@dataclass(frozen=True)
class RunResult:
    ticket_id: str
    message_id: str
    path: list[str]  # node names in the order they ran
    language: str | None
    review_reason: str | None
    # Identity of the sender of THIS message (`guards.sender.SenderIdentity` as a dict); None
    # when identify_sender did not run (automatic mail).
    sender: dict[str, Any] | None
    flags: list[str]  # per-run flags, e.g. `unverified_sender`
    # The stored `Classification` of this message as JSON; None when the run was not classified
    # or the model's answers were refused. Kept for a low-confidence run (for the human).
    classification: dict[str, Any] | None = None
    # Planned subtasks `{intent, sop_id, risk_tier}`, risk-descending; empty unless planned.
    subtasks: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    # The final graph state, read-only (`agent.tools.mcp_caller.run_identity_from_state`).
    state: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType(dict[str, Any]()))


Pipeline = Callable[[UUID, Lease], Awaitable[RunResult]]


def major(version: object) -> str | None:
    """MAJOR part of a "MAJOR.MINOR" version (None for anything else)."""
    if not isinstance(version, str) or "." not in version:
        return None
    return version.split(".", 1)[0]


def initial_state(ticket_id: UUID, message_id: UUID, *, graph_version: str) -> dict[str, Any]:
    """Input of a fresh run: EVERY per-run field is set, so nothing of an earlier run on the
    ticket's thread survives (the reducer fields are overwritten, not appended to)."""
    return {
        "ticket_id": str(ticket_id),
        "message_id": str(message_id),
        "graph_version": graph_version,
        "language": None,
        "auto_reply": False,
        "sender": None,
        "may_change_ticket": None,  # not decided: same as absent (automatic mail)
        "classification": None,
        "subtasks": [],
        "sop_results": [],
        "proposed_actions": [],
        "review_reason": None,
        "flags": Overwrite([]),
        "path": Overwrite([]),
    }


async def is_processed(session_factory: SessionFactory, message_id: str) -> bool:
    """True when the message has `processed_at` (or does not exist: nothing waits for it)."""
    try:
        key = UUID(message_id)
    except ValueError:
        return True
    async with session_factory() as session:
        stmt = select(Message.processed_at).where(Message.id == key)
        row = (await session.execute(stmt)).one_or_none()
        await session.rollback()
    return row is None or row[0] is not None


async def deps_of_run(deps: GraphDeps) -> GraphDeps:
    """The deps of one run: the tool schemas asked ONCE, before any node runs (M5.2 part 2a).

    `GraphDeps.tool_schemas` answers from its cache when the schemas are known (no fetch);
    when commerce-mcp was down at the worker's start-up it fetches again, so a later job sees
    the schemas without a worker restart. Its None (still down) leaves the static
    `mcp_tool_schemas`; an SOP that needs a tool then ends `erp_unavailable` (sop_start)."""
    if deps.tool_schemas is None:
        return deps
    schemas = await deps.tool_schemas.get()
    if schemas is None:
        return deps
    return replace(deps, mcp_tool_schemas=schemas)


def build_pipeline(deps: GraphDeps, *, checkpointer: Any = None) -> Pipeline:
    """`pipeline(message_id, lease)`; `checkpointer` is the worker's `AsyncPostgresSaver` (None:
    no checkpoint, every run is fresh)."""
    graph = build_graph(checkpointer=checkpointer)

    async def run_input(message_id: UUID, lease: Lease, config: Any) -> dict[str, Any] | None:
        version = GRAPH_VERSION  # the module attribute at THIS run
        fresh = initial_state(lease.ticket_id, message_id, graph_version=version)
        if checkpointer is None:
            return fresh
        snapshot = await graph.aget_state(config)
        values: Mapping[str, Any] = snapshot.values or {}
        pending = values.get("message_id")
        if not isinstance(pending, str) or await is_processed(deps.session_factory, pending):
            return fresh
        if pending != str(message_id):
            raise ThreadBusy(lease.ticket_id, pending)
        if major(values.get("graph_version")) == major(version):
            return None  # resume where the run stopped
        fresh["review_reason"] = GRAPH_VERSION_INCOMPATIBLE
        identified = await stored_effect(
            deps.session_factory, lease, node=identify_sender_node.NAME
        )
        if identified is not None:
            fresh["sender"] = identified.get("sender")
            fresh["may_change_ticket"] = identified.get("may_change_ticket")
        return fresh

    async def pipeline(message_id: UUID, lease: Lease) -> RunResult:
        if message_id != lease.message_id:
            raise ValueError("the lease was taken for another message")
        config = run_config(await deps_of_run(deps), lease)
        payload = await run_input(message_id, lease, config)
        final: dict[str, Any] = await graph.ainvoke(payload, config=config, durability="sync")
        return RunResult(
            ticket_id=str(lease.ticket_id),
            message_id=str(message_id),
            path=list(final.get("path", [])),
            language=final.get("language"),
            review_reason=final.get("review_reason"),
            sender=final.get("sender"),
            flags=list(final.get("flags", [])),
            classification=final.get("classification"),
            subtasks=list(final.get("subtasks") or []),
            state=MappingProxyType(dict(final)),
        )

    return pipeline


__all__ = [
    "GRAPH_VERSION",
    "GraphDeps",
    "Pipeline",
    "RunResult",
    "ThreadBusy",
    "build_pipeline",
    "deps_of_run",
    "initial_state",
    "is_processed",
    "major",
]
