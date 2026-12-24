"""The SOP subgraph run by node `run_sop` (plan §4.3; M5.2):

    sop_start -> sop_gather <-> sop_call_tool -> ... -> sop_gather -> sop_extract -> sop_decide
              -> sop_propose

Node names are a public contract (plan §4.6, AGENTS.md): added in M5.2, never renamed in place.
A review reason ends the subgraph where it is set: `unverified_sender`,
`buyer_message_needs_reply` (sop_start), `erp_unavailable` (sop_start, sop_call_tool),
`model_unavailable` (sop_gather, sop_extract), `step_budget_exceeded` (sop_gather: a call
proposed when the budget allows none; sop_call_tool: three turns without new facts),
`unsupported_change`, `needs_info` (sop_decide).

Durability (M5.1b): every node is wrapped like the ticket graph's (`agent.graph.durable`): the
lease is renewed and the node's recorded effect is read before it can call a model or a tool;
a recorded effect is returned as the node's update and the node does not run again. The
subgraph runs inside the `run_sop` task and inherits the ticket graph's checkpointer (its own
checkpoint namespace), so each superstep — one model turn, or one tool call — is checkpointed
under durability "sync"; a crash between a call's effect and its checkpoint replays that call
from its effect and sends nothing again. Per-node effect seq: subtask ordinal * 1000 + the
node's index in this SOP run (`agent.sop.state.seq_of`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import cache
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import (  # pyright: ignore[reportMissingTypeStubs]
    END,
    START,
    StateGraph,
)

from agent.deps import replayed_effect, run_context
from agent.sop import call_tool as call_tool_node
from agent.sop import gather as gather_node
from agent.sop import steps
from agent.sop.state import SopState, seq_of
from common import tracing

SopNode = Callable[[SopState, RunnableConfig], Awaitable[dict[str, Any]]]

SOP_NODE_NAMES: tuple[str, ...] = (
    steps.START,
    gather_node.NAME,
    call_tool_node.NAME,
    steps.EXTRACT,
    steps.DECIDE,
    steps.PROPOSE,
)
# Supersteps of one SOP run: start, at most max_tool_calls + 1 gather turns and as many calls,
# extract, decide, propose (8 calls: 21); the default LangGraph limit is 25.
RECURSION_LIMIT = 64


def _index(name: str, state: SopState) -> int:
    if name == gather_node.NAME:
        return int(state.get("turns", 0))
    if name == call_tool_node.NAME:
        return len(state.get("calls") or [])
    return 0


def sop_durable(name: str, node: SopNode) -> SopNode:
    async def run(state: SopState, config: RunnableConfig) -> dict[str, Any]:
        ctx = run_context(config)
        stored = await replayed_effect(ctx, name, seq=seq_of(state, _index(name, state)))
        if stored is not None:
            return stored
        with tracing.step(name):
            return await node(state, config)

    run.__name__ = name
    return run


def route_after_start(state: SopState) -> str:
    return END if state.get("review_reason") else gather_node.NAME


def route_after_gather(state: SopState) -> str:
    if state.get("review_reason"):
        return END
    pending = state.get("pending") or {}
    if pending.get("kind") == gather_node.CALL:
        return call_tool_node.NAME
    return steps.EXTRACT


def route_after_call(state: SopState) -> str:
    return END if state.get("review_reason") else gather_node.NAME


def route_after_extract(state: SopState) -> str:
    return END if state.get("review_reason") else steps.DECIDE


def route_after_decide(state: SopState) -> str:
    return END if state.get("review_reason") else steps.PROPOSE


NODES: tuple[tuple[str, SopNode], ...] = (
    (steps.START, steps.sop_start),
    (gather_node.NAME, gather_node.sop_gather),
    (call_tool_node.NAME, call_tool_node.sop_call_tool),
    (steps.EXTRACT, steps.sop_extract),
    (steps.DECIDE, steps.sop_decide),
    (steps.PROPOSE, steps.sop_propose),
)


@cache
def build_sop_graph() -> Any:
    """The compiled subgraph (no checkpointer of its own: it uses the parent run's)."""
    graph: Any = StateGraph(SopState)
    for name, node in NODES:
        graph.add_node(name, sop_durable(name, node))
    graph.add_edge(START, steps.START)
    graph.add_conditional_edges(
        steps.START, route_after_start, {END: END, gather_node.NAME: gather_node.NAME}
    )
    graph.add_conditional_edges(
        gather_node.NAME,
        route_after_gather,
        {END: END, call_tool_node.NAME: call_tool_node.NAME, steps.EXTRACT: steps.EXTRACT},
    )
    graph.add_conditional_edges(
        call_tool_node.NAME, route_after_call, {END: END, gather_node.NAME: gather_node.NAME}
    )
    graph.add_conditional_edges(
        steps.EXTRACT, route_after_extract, {END: END, steps.DECIDE: steps.DECIDE}
    )
    graph.add_conditional_edges(
        steps.DECIDE, route_after_decide, {END: END, steps.PROPOSE: steps.PROPOSE}
    )
    graph.add_edge(steps.PROPOSE, END)
    return graph.compile()


__all__ = [
    "RECURSION_LIMIT",
    "SOP_NODE_NAMES",
    "build_sop_graph",
    "route_after_call",
    "route_after_decide",
    "route_after_extract",
    "route_after_gather",
    "route_after_start",
    "sop_durable",
]
