"""Node names are a public contract (AGENTS.md, plan §4.1); FR-INT-04 noise detection."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from fakes.agent_api import agent_module, lookup

PLAN = Path(__file__).resolve().parents[3] / "specs" / "001-support-agent" / "plan.md"


def plan_node_names() -> set[str]:
    """Node labels of the §4.1 mermaid block (`A[normalize]`, `G[run_sop  subgraph]`, ...)."""
    text = PLAN.read_text(encoding="utf-8")
    section = text.split("### 4.1", 1)[1].split("### 4.2", 1)[0]
    block = re.search(r"```mermaid\n(.*?)```", section, re.DOTALL)
    assert block is not None
    return set(re.findall(r"\[([a-z_]+)\b", block.group(1)))


def test_plan_parsing_finds_the_known_nodes() -> None:
    names = plan_node_names()
    assert {"normalize", "guard_input", "close_silently", "update_ticket", "human_review"} <= names


def test_node_names_are_a_subset_of_plan_4_1() -> None:
    node_names = set(lookup("NODE_NAMES", "graph"))
    assert {"normalize", "guard_input", "close_silently", "update_ticket"} <= node_names
    assert node_names <= plan_node_names() | {"human_review"}, sorted(
        node_names - plan_node_names()
    )


is_auto_reply: Any = agent_module("nodes.guard_input").is_auto_reply


@pytest.mark.parametrize(
    "headers",
    [
        {"Auto-Submitted": ["auto-replied"]},
        {"Auto-Submitted": ["auto-generated"]},
        {"Auto-Submitted": ["AUTO-REPLIED"]},
        {"auto-submitted": ["auto-replied"]},
        {"AUTO-SUBMITTED": ["auto-replied"]},
        {"Auto-Submitted": ["no", "auto-replied"]},
        {"Precedence": ["bulk"]},
        {"Precedence": ["auto_reply"]},
        {"Precedence": ["junk"]},
        {"Precedence": ["Bulk"]},
        {"precedence": [" BULK "]},
        {"X-Autoreply": ["yes"]},
        {"X-Autoreply": ["no"]},
        {"x-autoreply": ["1"]},
        {"X-AUTOREPLY": [""]},
        {"From": ["a@x.example"], "Precedence": ["bulk"], "Subject": ["Out of office"]},
    ],
    ids=lambda h: str(h)[:60],
)
def test_auto_reply_headers_are_noise(headers: dict[str, list[str]]) -> None:
    assert is_auto_reply(headers) is True


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Auto-Submitted": ["no"]},
        {"Auto-Submitted": ["No"]},
        {"auto-submitted": [" NO "]},
        {"Precedence": ["list"]},
        {"Precedence": ["first-class"]},
        {"Precedence": ["normal"]},
        {"From": ["a@x.example"], "Subject": ["Where is my order"]},
        {"X-Mailer": ["Outlook"], "Message-ID": ["<a@x.example>"]},
    ],
    ids=lambda h: str(h)[:60],
)
def test_normal_mail_is_not_noise(headers: dict[str, list[str]]) -> None:
    assert is_auto_reply(headers) is False


# --- M3.3 ---------------------------------------------------------------------------------------
def test_identify_sender_is_a_node_of_the_plan_and_the_graph() -> None:
    assert "identify_sender" in plan_node_names()
    node_names = set(lookup("NODE_NAMES", "graph"))
    assert "identify_sender" in node_names
    assert {"normalize", "guard_input", "identify_sender"} <= node_names


def test_is_auto_reply_lives_in_common_and_guard_input_re_exports_it() -> None:
    import importlib

    common_fn: Any = importlib.import_module("common.mailheaders").is_auto_reply
    assert is_auto_reply is common_fn or all(
        is_auto_reply(h) == common_fn(h)
        for h in (
            {},
            {"Auto-Submitted": ["auto-replied"]},
            {"Precedence": ["bulk"]},
            {"X-Autoreply": ["yes"]},
            {"Auto-Submitted": ["no"]},
        )
    )
    assert common_fn({"Auto-Submitted": ["auto-generated"]}) is True
    assert common_fn({"Auto-Submitted": ["no"]}) is False


# --- M3.4 ---------------------------------------------------------------------------------------
M34_NODES = ("classify", "human_triage", "plan_subtasks")


def test_the_m34_nodes_are_in_the_plan_and_in_node_names() -> None:
    node_names = set(lookup("NODE_NAMES", "graph"))
    assert set(M34_NODES) <= plan_node_names()
    assert set(M34_NODES) <= node_names


def test_every_node_name_of_the_graph_appears_in_plan_4_1() -> None:
    node_names = list(lookup("NODE_NAMES", "graph"))
    assert len(node_names) == len(set(node_names))  # no node listed twice
    assert set(node_names) <= plan_node_names(), sorted(set(node_names) - plan_node_names())


def test_the_graph_has_exactly_the_nodes_named_in_node_names() -> None:
    graph: Any = lookup("build_graph", "graph")()
    compiled_nodes = set(graph.get_graph().nodes) - {"__start__", "__end__"}
    assert compiled_nodes == set(lookup("NODE_NAMES", "graph"))


def test_a_run_without_a_review_reason_goes_from_identify_sender_to_classify() -> None:
    route: Any = lookup("route_after_identify", "graph")
    assert route({"ticket_id": "t", "message_id": "m"}) == "classify"
    assert route({"ticket_id": "t", "message_id": "m", "review_reason": None}) == "classify"


@pytest.mark.parametrize("reason", ["cross_buyer_sender", "erp_unavailable", "model_unavailable"])
def test_a_run_with_a_review_reason_goes_to_human_review_not_to_classify(reason: str) -> None:
    route: Any = lookup("route_after_identify", "graph")
    assert route({"ticket_id": "t", "message_id": "m", "review_reason": reason}) == "human_review"


# M3.4 node list, transcribed: M3.6 adds no node (the caller is a tool wrapper, not a graph node).
# M5.2 adds exactly `run_sop` and `risk_gate` (the SOP subgraph and the risk gate).
M36_NODE_NAMES = (
    "normalize",
    "guard_input",
    "identify_sender",
    "close_silently",
    "classify",
    "human_triage",
    "plan_subtasks",
    "human_review",
    "update_ticket",
)
M52_NEW_NODES = ("run_sop", "risk_gate")


M54C_NEW_NODES = (
    "request_approval",
    "await_approval",
    "revalidate",
    "execute_actions",
    "escalate",
)


M61_NEW_NODES = ("draft_reply", "guard_output", "send_gate", "send_reply")


def test_m3_6_adds_no_graph_node() -> None:
    names = tuple(lookup("NODE_NAMES", "graph"))
    assert tuple(n for n in names if n in M36_NODE_NAMES) == M36_NODE_NAMES  # kept, same order
    # nothing but the M5.2 nodes and, since M5.4c, the five approval nodes (plan 4.6; none
    # renamed or removed: tests/unit/agent/test_m54c_graph_contract.py) and, since M6.1, the four
    # drafting nodes (graph 1.3); the M3.6 meaning stays: no M3.6 node was added or renamed
    expected_new = {*M52_NEW_NODES, *M54C_NEW_NODES, *M61_NEW_NODES}
    assert set(names) - set(M36_NODE_NAMES) == expected_new
    assert len(names) == len(M36_NODE_NAMES) + len(expected_new)
