"""`ticket_graph` (plan §4.1). Node names are a public contract (AGENTS.md, plan §4.6).

The intake part (M3.4): normalize → guard_input → close_silently | identify_sender →
human_review | classify → human_triage | human_review | plan_subtasks → update_ticket.
Automatic mail is closed before any sender lookup; every other message is identified (per
message, owner item A), also one that normalize already marked for a human. A run that has a
review reason after `identify_sender` goes to a human and is not classified. After `classify`:
`low_confidence` / `classification_schema_error` → `human_triage`, any other review reason
(`model_unavailable`) → `human_review`, else `plan_subtasks`.

Durable run (M5.1b, plan §4.1): compiled with the worker's checkpointer (`thread_id` = ticket
id). Every node is wrapped by `durable`: at its start it renews the run's lease (owner ruling
B) and looks up its recorded effect for this message; a recorded effect is returned as the
node's update without running the node again, so a node replayed after a crash calls no model
and no tool a second time. A run started with review reason `graph_version_incompatible` (a
pending run whose checkpoint has another major graph version, `agent.pipeline`) goes straight
to `human_review`.

SOPs (M5.2, plan §4.3): `plan_subtasks → run_sop` (the SOP subgraph `agent.sop.graph`, once
per subtask, in plan order) `→ risk_gate → update_ticket`. A review reason of an SOP run
(`step_budget_exceeded`, `erp_unavailable`, `needs_info`, `model_unavailable`,
`unverified_sender`, `buyer_message_needs_reply`, `unsupported_change`) goes straight to
`human_review`, as does one of the gate (`action_proposed`, `escalation_required`,
`action_blocked`). `run_sop` records one effect per subtask (seq = the subtask's ordinal).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import (  # pyright: ignore[reportMissingTypeStubs]
    END,
    START,
    StateGraph,
)

from agent.deps import GraphDeps, replayed_effect, run_context
from agent.nodes import classify as classify_node
from agent.nodes import close_silently as close_silently_node
from agent.nodes import guard_input as guard_input_node
from agent.nodes import human_review as human_review_node
from agent.nodes import human_triage as human_triage_node
from agent.nodes import identify_sender as identify_sender_node
from agent.nodes import normalize as normalize_node
from agent.nodes import plan_subtasks as plan_subtasks_node
from agent.nodes import risk_gate as risk_gate_node
from agent.nodes import run_sop as run_sop_node
from agent.nodes import update_ticket as update_ticket_node
from agent.state import TicketState

Node = Callable[[TicketState, RunnableConfig], Awaitable[dict[str, Any]]]
# Review reason of a resumed run whose checkpoint has another MAJOR graph version (plan §4.6).
GRAPH_VERSION_INCOMPATIBLE = "graph_version_incompatible"

NODE_NAMES: tuple[str, ...] = (
    normalize_node.NAME,
    guard_input_node.NAME,
    identify_sender_node.NAME,
    close_silently_node.NAME,
    classify_node.NAME,
    human_triage_node.NAME,
    plan_subtasks_node.NAME,
    run_sop_node.NAME,
    risk_gate_node.NAME,
    human_review_node.NAME,
    update_ticket_node.NAME,
)


def durable(name: str, node: Node, seq: Callable[[TicketState], int] | None = None) -> Node:
    """Renew the lease, then return the node's recorded effect if there is one, else run it.

    The recorded effect is read BEFORE the node can call a model or a tool. `seq` gives the
    effect's sequence number for a node that runs more than once per message (`run_sop`, once
    per subtask); 0 otherwise."""

    async def run(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
        ctx = run_context(config)
        stored = await replayed_effect(ctx, name, seq=0 if seq is None else seq(state))
        if stored is not None:
            return stored
        return await node(state, config)

    run.__name__ = name
    return run


def route_at_start(state: TicketState) -> str:
    if state.get("review_reason") == GRAPH_VERSION_INCOMPATIBLE:
        return human_review_node.NAME
    return normalize_node.NAME


def route_after_guard(state: TicketState) -> str:
    if state.get("auto_reply"):
        return close_silently_node.NAME
    return identify_sender_node.NAME


def route_after_identify(state: TicketState) -> str:
    if state.get("review_reason"):
        return human_review_node.NAME
    return classify_node.NAME


def route_after_classify(state: TicketState) -> str:
    reason = state.get("review_reason")
    if reason in classify_node.TRIAGE_REASONS:
        return human_triage_node.NAME
    if reason:
        return human_review_node.NAME
    return plan_subtasks_node.NAME


def route_after_run_sop(state: TicketState) -> str:
    """A review reason of an SOP run goes to a human; else the next subtask, else the gate."""
    if state.get("review_reason"):
        return human_review_node.NAME
    if run_sop_node.has_next_subtask(state):
        return run_sop_node.NAME
    return risk_gate_node.NAME


def route_after_risk_gate(state: TicketState) -> str:
    if state.get("review_reason"):
        return human_review_node.NAME
    return update_ticket_node.NAME


# Effect sequence of a node that runs more than once per message.
SEQ: dict[str, Callable[[TicketState], int]] = {run_sop_node.NAME: run_sop_node.ordinal_of}

NODES: tuple[tuple[str, Node], ...] = (
    (normalize_node.NAME, normalize_node.normalize),
    (guard_input_node.NAME, guard_input_node.guard_input),
    (identify_sender_node.NAME, identify_sender_node.identify_sender),
    (close_silently_node.NAME, close_silently_node.close_silently),
    (classify_node.NAME, classify_node.classify),
    (human_triage_node.NAME, human_triage_node.human_triage),
    (plan_subtasks_node.NAME, plan_subtasks_node.plan_subtasks),
    (run_sop_node.NAME, run_sop_node.run_sop),
    (risk_gate_node.NAME, risk_gate_node.risk_gate),
    (human_review_node.NAME, human_review_node.human_review),
    (update_ticket_node.NAME, update_ticket_node.update_ticket),
)


def build_graph(*, checkpointer: Any = None) -> Any:
    """The compiled graph. Run it with `agent.deps.run_config(deps, lease)`."""
    graph: Any = StateGraph(TicketState)
    for name, node in NODES:
        graph.add_node(name, durable(name, node, SEQ.get(name)))
    graph.add_conditional_edges(
        START,
        route_at_start,
        {human_review_node.NAME: human_review_node.NAME, normalize_node.NAME: normalize_node.NAME},
    )
    graph.add_edge(normalize_node.NAME, guard_input_node.NAME)
    graph.add_conditional_edges(
        guard_input_node.NAME,
        route_after_guard,
        {
            close_silently_node.NAME: close_silently_node.NAME,
            identify_sender_node.NAME: identify_sender_node.NAME,
        },
    )
    graph.add_conditional_edges(
        identify_sender_node.NAME,
        route_after_identify,
        {
            human_review_node.NAME: human_review_node.NAME,
            classify_node.NAME: classify_node.NAME,
        },
    )
    graph.add_conditional_edges(
        classify_node.NAME,
        route_after_classify,
        {
            human_triage_node.NAME: human_triage_node.NAME,
            human_review_node.NAME: human_review_node.NAME,
            plan_subtasks_node.NAME: plan_subtasks_node.NAME,
        },
    )
    graph.add_edge(human_triage_node.NAME, update_ticket_node.NAME)
    graph.add_edge(plan_subtasks_node.NAME, run_sop_node.NAME)
    graph.add_conditional_edges(
        run_sop_node.NAME,
        route_after_run_sop,
        {
            human_review_node.NAME: human_review_node.NAME,
            run_sop_node.NAME: run_sop_node.NAME,
            risk_gate_node.NAME: risk_gate_node.NAME,
        },
    )
    graph.add_conditional_edges(
        risk_gate_node.NAME,
        route_after_risk_gate,
        {
            human_review_node.NAME: human_review_node.NAME,
            update_ticket_node.NAME: update_ticket_node.NAME,
        },
    )
    graph.add_edge(close_silently_node.NAME, update_ticket_node.NAME)
    graph.add_edge(human_review_node.NAME, update_ticket_node.NAME)
    graph.add_edge(update_ticket_node.NAME, END)
    return graph.compile(checkpointer=checkpointer)


__all__ = [
    "GRAPH_VERSION_INCOMPATIBLE",
    "NODE_NAMES",
    "GraphDeps",
    "build_graph",
    "durable",
    "route_after_classify",
    "route_after_guard",
    "route_after_identify",
    "route_after_risk_gate",
    "route_after_run_sop",
    "route_at_start",
]
