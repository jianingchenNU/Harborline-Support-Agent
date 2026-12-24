"""The worker's inbound pipeline: one durable graph run per stored message (M5.1b, plan §4.1).

`build_pipeline(deps, checkpointer=...)` returns `pipeline(message_id, lease)`. The worker job
(`worker.main.process_inbound_message`) holds the ticket's fenced lease and passes it in; no
database session crosses the call: the nodes open their own short transactions and write their
effects only while the lease holds (owner ruling B, 2026-12-18; `agent.runs`).

One LangGraph thread per MESSAGE RUN (`thread_id = f"{ticket_id}:{message_id}"`, m5b-plan §4.1
D1, C-1; it was the ticket id until M5.4c: a legacy thread that names this message and is
unfinished is resumed where it is). Every `ainvoke` uses durability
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
- the ordering rule that replaces the thread per ticket (D1): another message of the ticket
  whose run started (its thread has a checkpoint), is not processed and is not parked (no request
  awaiting a decision or approved and unclosed) → `ThreadBusy` (the job defers; that message's
  own job resumes it). A parked run never holds the ticket.

A run that ends at the interrupt of `await_approval` is PARKED (`RunResult.outcome` "parked",
`processed_at` stays NULL); the pipeline checks that the interrupt for the new request is
persisted before it returns (LG5, T-RES-3). `pipeline.resume(approval_id, lease)` resumes it with
`Command(resume={interrupt_id: approval_id})`: the resume value is the approval id only (ruling C).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, cast
from uuid import UUID

from langgraph.types import Command, Overwrite
from sqlalchemy import select

from agent.approvals import DECIDED, parked_message_ids, read_effective
from agent.deps import THREAD_KEY, GraphDeps, run_config, thread_id_of
from agent.graph import GRAPH_VERSION_INCOMPATIBLE, build_graph
from agent.nodes import identify_sender as identify_sender_node
from agent.runs.effects import stored_effect
from agent.runs.lease import Lease, SessionFactory
from agent.tools.mcp_http import TracedToolCaller
from common.tickets.models import Message

# "MAJOR.MINOR" of `ticket_graph` (plan §4.6). Raise MAJOR when a checkpoint of the old graph
# cannot be resumed by the new code (a node removed or renamed, a state field changed in
# meaning); MINOR for compatible changes. Read at each run, never cached.
GRAPH_VERSION = "1.3"  # 1.1 (M5.2): nodes run_sop and risk_gate, fields sop_results and
# proposed_actions added; nothing renamed or removed, so a 1.0 checkpoint resumes (plan §4.6).
# 1.2 (M5.4c): nodes request_approval, await_approval, revalidate, execute_actions, escalate and
# the approval fields added (m5b-plan §4.1); a 1.1 run resumed under 1.2 keeps the M5a routes.
# 1.3 (M6.1): nodes draft_reply, guard_output, send_gate, send_reply and the fields draft and
# reply_hold added (default None); a 1.2 run resumed under 1.3 keeps the 1.2 routes.
PROCESSED, PARKED = "processed", "parked"
SUPERSEDED, ALREADY_RESUMED = "superseded", "already_resumed"
MAX_ROUNDS_PER_JOB = 4  # resumes of one job: the request's round and re-parks on decided ones


class ThreadBusy(Exception):
    """Another message of the ticket has a started, unfinished and unparked run (m5b-plan §4.1
    D1); this message must wait."""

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
    # M5.4c: "processed" (END reached), "parked" (at `await_approval`; `approval_id` names the
    # request), and for a resume "superseded" / "already_resumed" (nothing was run).
    outcome: str = PROCESSED
    approval_id: str | None = None

    @property
    def parked(self) -> bool:
        return self.outcome == PARKED


Pipeline = Callable[[UUID, Lease], Awaitable[RunResult]]  # a `TicketPipeline` is one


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
        "input_guards": None,
        "ticket_actionable": None,
        "sender": None,
        "may_change_ticket": None,  # not decided: same as absent (automatic mail)
        "classification": None,
        "subtasks": [],
        "sop_results": [],
        "proposed_actions": [],
        "gate_decisions": [],
        "approval_round": 0,
        "revalidate_mode": None,
        "approval_id": None,
        "approval_outcome": None,
        "executed_actions": [],
        "classification_applied": False,
        "sanctions_screen": None,
        "escalation": None,
        "draft": None,
        "reply_hold": None,
        "reply_sent": None,
        "guard_findings": [],
        "guard_attempts": 0,
        "guard_hold": None,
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
    if deps.mcp_call_tool is not None:
        deps = replace(deps, mcp_call_tool=TracedToolCaller(deps.mcp_call_tool))
    if deps.tool_schemas is None:
        return deps
    schemas = await deps.tool_schemas.get()
    if schemas is None:
        return deps
    return replace(deps, mcp_tool_schemas=schemas)


async def _legacy_values(graph: Any, ticket_id: UUID) -> Mapping[str, Any]:
    """The values of the ticket's M5a thread (`thread_id` = ticket id), if any."""
    snapshot = await graph.aget_state({"configurable": {THREAD_KEY: str(ticket_id)}})
    return snapshot.values or {}


def _interrupts(snapshot: Any) -> list[Any]:
    return [i for task in snapshot.tasks for i in task.interrupts]


def _approval_of(interrupt: Any) -> str | None:
    value: object = getattr(interrupt, "value", None)
    if isinstance(value, Mapping):
        found = cast(Mapping[str, Any], value).get("approval_id")
        return found if isinstance(found, str) else None
    return None


class TicketPipeline:
    """`pipeline(message_id, lease)` (the inbound run) and `pipeline.resume(approval_id, lease)`
    (the resume job, m5b-plan §4.3) over one compiled graph and its checkpointer."""

    def __init__(self, deps: GraphDeps, checkpointer: Any) -> None:
        self.deps = deps
        self.checkpointer = checkpointer
        self.graph = build_graph(checkpointer=checkpointer)

    # --- threads and ordering (D1) ---------------------------------------------------------
    async def _config(self, deps: GraphDeps, lease: Lease) -> Any:
        """The message's thread; a legacy (M5a) thread of the ticket that names this message
        and is unfinished is resumed where it is."""
        if self.checkpointer is not None:
            legacy = await _legacy_values(self.graph, lease.ticket_id)
            if legacy.get("message_id") == str(lease.message_id):
                return run_config(deps, lease, thread_id=str(lease.ticket_id))
        return run_config(deps, lease)

    async def _another_run_is_open(self, lease: Lease) -> str | None:
        """m5b-plan §4.1 D1 (replaces the thread-per-ticket `ThreadBusy` rule): another message
        of the ticket whose run started (its thread has a checkpoint), is not processed and is
        not parked → its id (this message waits); else None."""
        if self.checkpointer is None:
            return None
        async with self.deps.session_factory() as session:
            stmt = select(Message.id).where(
                Message.ticket_id == lease.ticket_id,
                Message.processed_at.is_(None),
                Message.id != lease.message_id,
            )
            others = set((await session.execute(stmt)).scalars().all())
            parked = await parked_message_ids(session, lease.ticket_id)
            await session.rollback()
        for other in sorted(others - parked, key=str):
            config = {"configurable": {THREAD_KEY: thread_id_of(lease.ticket_id, other)}}
            if await self.checkpointer.aget_tuple(config) is not None:
                return str(other)
        legacy = await _legacy_values(self.graph, lease.ticket_id)
        pending = legacy.get("message_id")
        if isinstance(pending, str) and pending != str(lease.message_id):
            try:
                pending_id = UUID(pending)
            except ValueError:
                return None
            if pending_id in others and pending_id not in parked:
                return pending
        return None

    # --- the inbound run -----------------------------------------------------------------------
    async def _run_input(self, lease: Lease, config: Any) -> dict[str, Any] | None:
        version = GRAPH_VERSION  # the module attribute at THIS run
        fresh = initial_state(lease.ticket_id, lease.message_id, graph_version=version)
        if self.checkpointer is None:
            return fresh
        snapshot = await self.graph.aget_state(config)
        values: Mapping[str, Any] = snapshot.values or {}
        pending = values.get("message_id")
        if not isinstance(pending, str) or await is_processed(self.deps.session_factory, pending):
            return fresh
        if pending != str(lease.message_id):  # a legacy thread of another message
            raise ThreadBusy(lease.ticket_id, pending)
        if major(values.get("graph_version")) == major(version):
            return None  # resume where the run stopped
        fresh["review_reason"] = GRAPH_VERSION_INCOMPATIBLE
        identified = await stored_effect(
            self.deps.session_factory, lease, node=identify_sender_node.NAME
        )
        if identified is not None:
            fresh["sender"] = identified.get("sender")
            fresh["may_change_ticket"] = identified.get("may_change_ticket")
        return fresh

    async def __call__(self, message_id: UUID, lease: Lease) -> RunResult:
        if message_id != lease.message_id:
            raise ValueError("the lease was taken for another message")
        waiting_for = await self._another_run_is_open(lease)
        if waiting_for is not None:
            raise ThreadBusy(lease.ticket_id, waiting_for)
        config = await self._config(await deps_of_run(self.deps), lease)
        if self.checkpointer is not None:
            snapshot = await self.graph.aget_state(config)
            if _interrupts(snapshot):  # parked: input would only raise a new interrupt (R-1)
                return self._result(lease, dict(snapshot.values or {}), PARKED)
        payload = await self._run_input(lease, config)
        final = await self.graph.ainvoke(payload, config=config, durability="sync")
        return await self._finish(lease, config, final)

    # --- the resume run (m5b-plan §4.3 step 3) --------------------------------------------------
    async def resume(self, approval_id: UUID, lease: Lease) -> RunResult:
        """Resume the message's run for a decided request. Branch order when the request's
        interrupt is not pending (S-R2-4): another approval's interrupt is pending →
        `superseded` (no `ainvoke`); the message is processed → `already_resumed`; else the run
        passed `await_approval` and stopped later → `ainvoke(None)`. A run that parks again on a
        request that is already decided is resumed at once (step 4)."""
        config = await self._config(await deps_of_run(self.deps), lease)
        wanted = str(approval_id)
        for _ in range(MAX_ROUNDS_PER_JOB):
            snapshot = await self.graph.aget_state(config)
            interrupts = _interrupts(snapshot)
            match = next((i for i in interrupts if _approval_of(i) == wanted), None)
            if match is not None:
                command = Command(resume={match.id: wanted})
                final = await self.graph.ainvoke(command, config=config, durability="sync")
            elif interrupts:
                return self._result(lease, dict(snapshot.values or {}), SUPERSEDED)
            elif await is_processed(self.deps.session_factory, str(lease.message_id)):
                return self._result(lease, dict(snapshot.values or {}), ALREADY_RESUMED)
            else:
                final = await self.graph.ainvoke(None, config=config, durability="sync")
            result = await self._finish(lease, config, final)
            if result.outcome != PARKED or result.approval_id is None:
                return result
            ref = await read_effective(self.deps.session_factory, UUID(result.approval_id))
            if ref is None or ref.status not in DECIDED:
                return result
            wanted = result.approval_id  # parked on a request that is already decided
        raise RuntimeError("the resume did not settle within the round limit")

    # --- results ---------------------------------------------------------------------------
    async def _finish(self, lease: Lease, config: Any, final: Mapping[str, Any]) -> RunResult:
        raised = list(final.get("__interrupt__") or [])
        if not raised:
            return self._result(lease, final, PROCESSED)
        approval = _approval_of(raised[0])
        if self.checkpointer is not None:  # LG5: the interrupt must be persisted (T-RES-3)
            snapshot = await self.graph.aget_state(config)
            if approval is None or approval not in {_approval_of(i) for i in _interrupts(snapshot)}:
                raise RuntimeError("the run parked but its interrupt is not persisted")
        return self._result(lease, final, PARKED, approval_id=approval)

    @staticmethod
    def _result(
        lease: Lease, final: Mapping[str, Any], outcome: str, *, approval_id: str | None = None
    ) -> RunResult:
        values = {k: v for k, v in final.items() if k != "__interrupt__"}
        return RunResult(
            ticket_id=str(lease.ticket_id),
            message_id=str(lease.message_id),
            path=list(values.get("path", [])),
            language=values.get("language"),
            review_reason=values.get("review_reason"),
            sender=values.get("sender"),
            flags=list(values.get("flags", [])),
            classification=values.get("classification"),
            subtasks=list(values.get("subtasks") or []),
            state=MappingProxyType(values),
            outcome=outcome,
            approval_id=approval_id,
        )


def build_pipeline(deps: GraphDeps, *, checkpointer: Any = None) -> TicketPipeline:
    """`pipeline(message_id, lease)` and `pipeline.resume(approval_id, lease)`; `checkpointer`
    is the worker's `AsyncPostgresSaver` (None: no checkpoint, every run is fresh)."""
    return TicketPipeline(deps, checkpointer)


__all__ = [
    "GRAPH_VERSION",
    "GraphDeps",
    "Pipeline",
    "RunResult",
    "ThreadBusy",
    "TicketPipeline",
    "build_pipeline",
    "deps_of_run",
    "initial_state",
    "is_processed",
    "major",
]
