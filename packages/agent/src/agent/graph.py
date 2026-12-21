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

Approvals (M5.4c, graph 1.2, m5b-plan §4.2; thread per message run since M5.4c, D1):
`risk_gate → request_approval → await_approval` (interrupt; the run parks) `→ revalidate →
execute_actions` (one action per superstep) `→ human_review` (`reply_required`); `escalate`
→ `update_ticket`.

Escalation (M5.5, m5b-plan §6): `identify_sender → escalate` on a sanctions screen hit (before
`classify`, whatever the review reason), `plan_subtasks → escalate` for any R4 subtask (before
any SOP runs), `risk_gate`/`revalidate → escalate` on an `escalate` outcome; `escalate →
update_ticket`. Effect seqs (§4.6): `risk_gate` and `request_approval` =
the approval round, `revalidate` = round * 10 + mode, `execute_actions` = round * 100 + action
index. A run with proposals and an SOP review reason goes to the gate (D4). A run that started
under graph 1.0/1.1 keeps the M5a routes.

Input guards (M6.2a, m6-plan; no node added or renamed, two edges added: `classify → escalate`
and `run_sop → escalate`): `guard_input` runs the code-only detectors. BEC content and R4 wording
escalate before any SOP whatever the classifier answered: after `classify` through
`plan_subtasks → escalate` when the classification stands, else `classify → escalate`; after
`identify_sender` when the lookup gave a review reason (the run is not classified then). The
injection heuristic OR the classifier's flag gives `classify` the review reason
`injection_suspected` → `human_review`. A destination screen hit of `sop_decide` (the order's
ship-to country or consignee on the demo list) ends the SOP run with `sanctions_hit` → `run_sop
→ escalate`, nothing proposed is gated or executed.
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
from agent.nodes import await_approval as await_approval_node
from agent.nodes import classify as classify_node
from agent.nodes import close_silently as close_silently_node
from agent.nodes import escalate as escalate_node
from agent.nodes import execute_actions as execute_actions_node
from agent.nodes import guard_input as guard_input_node
from agent.nodes import human_review as human_review_node
from agent.nodes import human_triage as human_triage_node
from agent.nodes import identify_sender as identify_sender_node
from agent.nodes import normalize as normalize_node
from agent.nodes import plan_subtasks as plan_subtasks_node
from agent.nodes import request_approval as request_approval_node
from agent.nodes import revalidate as revalidate_node
from agent.nodes import risk_gate as risk_gate_node
from agent.nodes import run_sop as run_sop_node
from agent.nodes import update_ticket as update_ticket_node
from agent.nodes.guard_input import escalation_reasons
from agent.state import TicketState

Node = Callable[[TicketState, RunnableConfig], Awaitable[dict[str, Any]]]
# Review reason of a resumed run whose checkpoint has another MAJOR graph version (plan §4.6).
GRAPH_VERSION_INCOMPATIBLE = "graph_version_incompatible"
SANCTIONS_HIT = "sanctions_hit"  # review reason of an SOP run whose order is screened out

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
    # M5.4c (graph 1.2, m5b-plan §4.2): the approval path; listed in plan §4.6
    request_approval_node.NAME,
    await_approval_node.NAME,
    revalidate_node.NAME,
    execute_actions_node.NAME,
    escalate_node.NAME,
)


def durable(name: str, node: Node, seq: Callable[[TicketState], int] | None = None) -> Node:
    """Renew the lease, then return the node's recorded effect if there is one, else run it.

    The recorded effect is read BEFORE the node can call a model or a tool. `seq` gives the
    effect's sequence number for a node that runs more than once per message (`run_sop`, once
    per subtask; the approval nodes, per round and action); 0 otherwise. `await_approval` records
    no effect: it always runs, so on resume its `interrupt()` returns the resume value."""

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
    """A sanctions screen hit (m5b-plan §6.2) escalates before anything else, also over a review
    reason of the lookup: the screen read our copy of the text, no model was asked. Else a review
    reason → a human; else `classify`."""
    screen = state.get("sanctions_screen") or {}
    if screen.get("hit") is True:
        return escalate_node.NAME
    if state.get("review_reason"):
        # M6.2a: BEC content or R4 wording escalates also when the run will not be classified
        return escalate_node.NAME if escalation_reasons(state) else human_review_node.NAME
    return classify_node.NAME


def route_after_classify(state: TicketState) -> str:
    """M6.2a: BEC content or R4 wording escalates whatever the classifier answered (through
    `plan_subtasks` when the classification stands, so its subtasks are on the case; directly
    when it does not); then the classifier's reasons (`injection_suspected` → `human_review`)."""
    reason = state.get("review_reason")
    if escalation_reasons(state) and not risk_gate_node.is_legacy(state):
        return escalate_node.NAME if reason else plan_subtasks_node.NAME
    if reason in classify_node.TRIAGE_REASONS:
        return human_triage_node.NAME
    if reason:
        return human_review_node.NAME
    return plan_subtasks_node.NAME


def route_after_plan_subtasks(state: TicketState) -> str:
    """m5b-plan §6.1: any planned subtask of tier R4 escalates before any SOP runs (no SOP model
    call, no tool call for the run). A run that started under graph 1.0/1.1 keeps the M5a
    route."""
    if risk_gate_node.is_legacy(state):
        return run_sop_node.NAME
    if escalation_reasons(state) or any(
        int(s.get("risk_tier") or 0) >= escalate_node.R4_TIER for s in state.get("subtasks") or []
    ):
        return escalate_node.NAME
    return run_sop_node.NAME


def route_after_run_sop(state: TicketState) -> str:
    """A review reason of an SOP run goes to a human when nothing was proposed (and always for a
    legacy run); with proposals it goes to the gate (D4: every valid proposal is gated, the run
    executes nothing). Else the next subtask, else the gate. M6.2a: a destination screen hit
    (`sanctions_hit`) escalates at once, whatever was proposed."""
    if state.get("review_reason") == SANCTIONS_HIT and not risk_gate_node.is_legacy(state):
        return escalate_node.NAME
    if state.get("review_reason"):
        if state.get("proposed_actions") and not risk_gate_node.is_legacy(state):
            return risk_gate_node.NAME
        return human_review_node.NAME
    if run_sop_node.has_next_subtask(state):
        return run_sop_node.NAME
    return risk_gate_node.NAME


def route_after_risk_gate(state: TicketState) -> str:
    """m5b-plan §4.2. A legacy (1.0/1.1) run keeps the M5a rule: a review reason → human_review,
    else update_ticket; it never enters the approval nodes (S2)."""
    reason = state.get("review_reason")
    if risk_gate_node.is_legacy(state):
        return human_review_node.NAME if reason else update_ticket_node.NAME
    if reason == risk_gate_node.ESCALATION_REQUIRED:
        return escalate_node.NAME
    if reason:
        return human_review_node.NAME
    actions = list(state.get("proposed_actions") or [])
    if not actions:
        return update_ticket_node.NAME
    decisions = list(state.get("gate_decisions") or [])
    # M6.1c (owner decision 3): an `auto` R2/R3 action runs without a request only when the
    # worker's own allowlist covers it (`auto_execute` exactly true, set by `risk_gate`);
    # commerce-mcp's MCP_AUTO_EXECUTE_ACTIONS is the second key, checked by the server
    all_auto = len(decisions) == len(actions) and all(
        d.get("outcome") == "auto" and (a.get("tier") == "R1" or d.get("auto_execute") is True)
        for d, a in zip(decisions, actions, strict=True)
    )
    return execute_actions_node.NAME if all_auto else request_approval_node.NAME


def route_after_request_approval(state: TicketState) -> str:
    """A ticket that stopped being agent-actionable before the request was written → a human."""
    if state.get("review_reason"):
        return human_review_node.NAME
    return await_approval_node.NAME


def route_after_await_approval(state: TicketState) -> str:
    """Only an `approved` decision reaches `revalidate`; anything else goes to a human (fail
    closed: an unknown outcome never reaches `execute_actions`)."""
    if state.get("approval_outcome") == "approved":
        return revalidate_node.NAME
    return human_review_node.NAME


def route_after_revalidate(state: TicketState) -> str:
    """Unchanged → execute; a new round (the request id was cleared with the new proposals) →
    the gate; a reason → its node."""
    reason = state.get("review_reason")
    if reason == risk_gate_node.ESCALATION_REQUIRED:
        return escalate_node.NAME
    if reason:
        return human_review_node.NAME
    if state.get("approval_id") is None:
        return risk_gate_node.NAME
    return execute_actions_node.NAME


def route_after_execute_actions(state: TicketState) -> str:
    """A reason (all done: `reply_required`; refused; unconfirmed) → a human; a conflict, an
    expired or spent token → `revalidate` (rebuild mode); else the next action."""
    if state.get("review_reason"):
        return human_review_node.NAME
    if state.get("revalidate_mode") == revalidate_node.REBUILD:
        return revalidate_node.NAME
    return execute_actions_node.NAME


def _round(state: TicketState) -> int:
    return int(state.get("approval_round") or 0)


# Effect sequence of a node that runs more than once per message.
SEQ: dict[str, Callable[[TicketState], int]] = {
    run_sop_node.NAME: run_sop_node.ordinal_of,
    risk_gate_node.NAME: _round,
    request_approval_node.NAME: _round,
    revalidate_node.NAME: revalidate_node.seq_of,
    execute_actions_node.NAME: execute_actions_node.seq_of,
}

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
    (request_approval_node.NAME, request_approval_node.request_approval),
    (await_approval_node.NAME, await_approval_node.await_approval),
    (revalidate_node.NAME, revalidate_node.revalidate),
    (execute_actions_node.NAME, execute_actions_node.execute_actions),
    (escalate_node.NAME, escalate_node.escalate),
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
            escalate_node.NAME: escalate_node.NAME,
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
            escalate_node.NAME: escalate_node.NAME,
        },
    )
    graph.add_edge(human_triage_node.NAME, update_ticket_node.NAME)
    graph.add_conditional_edges(
        plan_subtasks_node.NAME,
        route_after_plan_subtasks,
        {escalate_node.NAME: escalate_node.NAME, run_sop_node.NAME: run_sop_node.NAME},
    )
    graph.add_conditional_edges(
        run_sop_node.NAME,
        route_after_run_sop,
        {
            human_review_node.NAME: human_review_node.NAME,
            run_sop_node.NAME: run_sop_node.NAME,
            risk_gate_node.NAME: risk_gate_node.NAME,
            escalate_node.NAME: escalate_node.NAME,
        },
    )
    graph.add_conditional_edges(
        risk_gate_node.NAME,
        route_after_risk_gate,
        {
            human_review_node.NAME: human_review_node.NAME,
            update_ticket_node.NAME: update_ticket_node.NAME,
            escalate_node.NAME: escalate_node.NAME,
            request_approval_node.NAME: request_approval_node.NAME,
            execute_actions_node.NAME: execute_actions_node.NAME,
        },
    )
    graph.add_conditional_edges(
        request_approval_node.NAME,
        route_after_request_approval,
        {
            await_approval_node.NAME: await_approval_node.NAME,
            human_review_node.NAME: human_review_node.NAME,
        },
    )
    graph.add_conditional_edges(
        await_approval_node.NAME,
        route_after_await_approval,
        {
            revalidate_node.NAME: revalidate_node.NAME,
            human_review_node.NAME: human_review_node.NAME,
        },
    )
    graph.add_conditional_edges(
        revalidate_node.NAME,
        route_after_revalidate,
        {
            execute_actions_node.NAME: execute_actions_node.NAME,
            risk_gate_node.NAME: risk_gate_node.NAME,
            human_review_node.NAME: human_review_node.NAME,
            escalate_node.NAME: escalate_node.NAME,
        },
    )
    graph.add_conditional_edges(
        execute_actions_node.NAME,
        route_after_execute_actions,
        {
            execute_actions_node.NAME: execute_actions_node.NAME,
            revalidate_node.NAME: revalidate_node.NAME,
            human_review_node.NAME: human_review_node.NAME,
        },
    )
    graph.add_edge(escalate_node.NAME, update_ticket_node.NAME)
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
    "route_after_await_approval",
    "route_after_classify",
    "route_after_execute_actions",
    "route_after_guard",
    "route_after_identify",
    "route_after_plan_subtasks",
    "route_after_request_approval",
    "route_after_revalidate",
    "route_after_risk_gate",
    "route_after_run_sop",
    "route_at_start",
]
