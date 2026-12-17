"""`ticket_graph` (plan §4.1). Node names are a public contract (AGENTS.md, plan §4.6).

The intake part so far: normalize → guard_input → close_silently | identify_sender →
(human_review) → update_ticket. Automatic mail is closed before any sender lookup; every other
message is identified (per message, owner item A), also one that normalize already marked for a
human. A message without a review reason ends after `identify_sender` until classify (M3.4) is
added. Compiled without a checkpointer (M5.1 adds it).
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import (  # pyright: ignore[reportMissingTypeStubs]
    END,
    START,
    StateGraph,
)

from agent.deps import GraphDeps
from agent.nodes import close_silently as close_silently_node
from agent.nodes import guard_input as guard_input_node
from agent.nodes import human_review as human_review_node
from agent.nodes import identify_sender as identify_sender_node
from agent.nodes import normalize as normalize_node
from agent.nodes import update_ticket as update_ticket_node
from agent.state import TicketState

NODE_NAMES: tuple[str, ...] = (
    normalize_node.NAME,
    guard_input_node.NAME,
    identify_sender_node.NAME,
    close_silently_node.NAME,
    human_review_node.NAME,
    update_ticket_node.NAME,
)


def route_after_guard(state: TicketState) -> str:
    if state.get("auto_reply"):
        return close_silently_node.NAME
    return identify_sender_node.NAME


def route_after_identify(state: TicketState) -> str:
    if state.get("review_reason"):
        return human_review_node.NAME
    return END


def build_graph() -> Any:
    """The compiled graph. Run it with `agent.deps.run_config(session, deps)`."""
    graph: Any = StateGraph(TicketState)
    graph.add_node(normalize_node.NAME, normalize_node.normalize)
    graph.add_node(guard_input_node.NAME, guard_input_node.guard_input)
    graph.add_node(identify_sender_node.NAME, identify_sender_node.identify_sender)
    graph.add_node(close_silently_node.NAME, close_silently_node.close_silently)
    graph.add_node(human_review_node.NAME, human_review_node.human_review)
    graph.add_node(update_ticket_node.NAME, update_ticket_node.update_ticket)
    graph.add_edge(START, normalize_node.NAME)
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
        {human_review_node.NAME: human_review_node.NAME, END: END},
    )
    graph.add_edge(close_silently_node.NAME, update_ticket_node.NAME)
    graph.add_edge(human_review_node.NAME, update_ticket_node.NAME)
    graph.add_edge(update_ticket_node.NAME, END)
    return graph.compile()


__all__ = [
    "NODE_NAMES",
    "GraphDeps",
    "build_graph",
    "route_after_guard",
    "route_after_identify",
]
