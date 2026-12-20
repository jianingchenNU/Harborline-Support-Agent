# ruff: noqa: PT018, E501
"""M5.5 (m5b-plan §4.2, §4.6, §6.1, §6.3): the graph contract of escalation, pure.

Owner decisions (quoted):
- constitution: the agent never acts on an escalated case (FR-ESC-01/02);
- mandate: "no live model spend in M5b: escalation detection must be deterministic or use the
  existing classification output" (D-NOMODEL);
- plan §6.1: "Multiple triggers: reasons are all recorded; the status reason is the first in table
  order";
- plan §6.3: "No reply: `escalate` never touches the outbound port".

Interfaces FIXED here for the implementer (the plan leaves the names open):
- `agent.graph.route_after_plan_subtasks(state) -> "escalate" | "run_sop"` (any subtask whose
  `risk_tier` is 4 escalates BEFORE any SOP runs);
- `agent.graph.route_after_identify` sends a state whose `sanctions_screen["hit"]` is true to
  `escalate` (plan §4.2: identify_sender -> escalate), a state with a review reason but no hit to
  `human_review` as before, else `classify`;
- `agent.nodes.escalate.REASON_ORDER` (the table order of §6.1) and
  `agent.nodes.escalate.first_reason(reasons) -> str` (the status reason of several triggers);
- `agent.nodes.escalate.R4_REASONS = {"payment_details_change", "legal_or_chargeback"}` and
  `agent.nodes.escalate.reason_of_intent(intent) -> str | None`;
- `agent.pipeline.initial_state` resets `sanctions_screen` and `escalation` to None.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

SRC = Path(__file__).resolve().parents[3] / "packages" / "agent" / "src" / "agent"
TABLE_ORDER = (
    "payment_details_change",
    "legal_or_chargeback",
    "tier_r4",
    "sanctions_hit",
    "verdict_escalate",
    "bec_suspected",
)


def mod(name: str) -> Any:
    return importlib.import_module(name)


def base(**kw: Any) -> dict[str, Any]:
    return {"ticket_id": "t", "message_id": "m", **kw}


def subtask(intent: str, tier: int) -> dict[str, Any]:
    return {"intent": intent, "sop_id": "SOP-X", "risk_tier": tier}


# --- routes ------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("subtasks", "expected"),
    [
        ([subtask("payment_details_change", 4)], "escalate"),
        ([subtask("legal_or_chargeback", 4)], "escalate"),
        ([subtask("order_status", 1), subtask("payment_details_change", 4)], "escalate"),
        ([subtask("refund_request", 3), subtask("order_status", 1)], "run_sop"),
        ([subtask("order_status", 1)], "run_sop"),
    ],
)
def test_any_r4_subtask_escalates_before_an_sop_runs(
    subtasks: list[dict[str, Any]], expected: str
) -> None:
    route = mod("agent.graph").route_after_plan_subtasks
    assert route(base(subtasks=subtasks)) == expected


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (
            {"sanctions_screen": {"hit": True, "matched": ["Restrictedland"], "list_version": "1"}},
            "escalate",
        ),
        ({"sanctions_screen": {"hit": False, "matched": [], "list_version": "1"}}, "classify"),
        ({"sanctions_screen": None}, "classify"),
        ({}, "classify"),
        ({"review_reason": "erp_unavailable"}, "human_review"),
        ({"review_reason": "cross_buyer_sender"}, "human_review"),
        (
            {
                "review_reason": "erp_unavailable",
                "sanctions_screen": {"hit": True, "matched": ["X"], "list_version": "1"},
            },
            "escalate",  # a hit is never swallowed by an unavailable lookup: the text is ours
        ),
    ],
)
def test_route_after_identify_sends_a_sanctions_hit_to_escalate(
    state: dict[str, Any], expected: str
) -> None:
    assert mod("agent.graph").route_after_identify(base(**state)) == expected


def test_the_escalate_node_has_one_edge_out_to_update_ticket() -> None:
    graph = mod("agent.graph").build_graph()
    edges = {(e.source, e.target) for e in graph.get_graph().edges}
    assert ("escalate", "update_ticket") in edges
    assert {t for s, t in edges if s == "escalate"} == {"update_ticket"}
    sources = {s for s, t in edges if t == "escalate"}
    assert {"identify_sender", "plan_subtasks", "risk_gate", "revalidate"} <= sources


def test_node_names_are_unchanged_by_m55() -> None:
    names = set(mod("agent.graph").NODE_NAMES)
    assert "escalate" in names
    assert {"identify_sender", "plan_subtasks", "human_review", "update_ticket"} <= names


def test_a_fresh_run_resets_the_escalation_fields() -> None:
    state = mod("agent.pipeline").initial_state(
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
        graph_version="1.2",
    )
    assert state["sanctions_screen"] is None and state["escalation"] is None


def test_the_state_declares_the_escalation_fields() -> None:
    hints = mod("agent.state").TicketState.__annotations__
    assert {"sanctions_screen", "escalation"} <= set(hints)


# --- the reason of several triggers (pure) -----------------------------------------------------------
def test_the_reason_table_order_is_the_plan_order() -> None:
    assert tuple(mod("agent.nodes.escalate").REASON_ORDER) == TABLE_ORDER


@given(st.sets(st.sampled_from(TABLE_ORDER), min_size=1), st.randoms())
def test_the_status_reason_is_the_first_trigger_in_table_order(reasons: set[str], rnd: Any) -> None:
    shuffled = list(reasons)
    rnd.shuffle(shuffled)
    got = mod("agent.nodes.escalate").first_reason(shuffled)
    assert got == min(reasons, key=TABLE_ORDER.index)


def test_an_unknown_trigger_is_refused_not_guessed() -> None:
    with pytest.raises((ValueError, KeyError)):
        mod("agent.nodes.escalate").first_reason(["some_new_thing"])
    with pytest.raises((ValueError, KeyError)):
        mod("agent.nodes.escalate").first_reason([])


@pytest.mark.parametrize(
    ("intent", "reason"),
    [
        ("payment_details_change", "payment_details_change"),
        ("legal_or_chargeback", "legal_or_chargeback"),
        ("order_status", None),
        ("refund_request", None),
        ("auto_reply_or_noise", None),
    ],
)
def test_only_the_two_r4_intents_have_an_intent_reason(intent: str, reason: str | None) -> None:
    assert mod("agent.nodes.escalate").reason_of_intent(intent) == reason


# --- static: the node never sends and never calls a tool -------------------------------------------
def test_the_escalate_node_never_touches_outbound_or_tools() -> None:
    source = (SRC / "nodes" / "escalate.py").read_text(encoding="utf-8")
    code = re.sub(r'""".*?"""', "", source, flags=re.S)
    for forbidden in ("outbound", "mcp_call_tool", "McpToolCaller", "models.get", "send("):
        assert forbidden not in code, f"escalate.py must not use {forbidden!r}"
