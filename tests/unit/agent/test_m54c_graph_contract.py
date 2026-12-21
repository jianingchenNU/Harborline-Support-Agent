"""M5.4c T-GRAPH-1 (the routing table of m5b-plan §4.2, the structural part), T-GRAPH-2 (node
names are a public contract) and T-KEY-1 (the round key formula, §4.4 "Rounds never
double-apply", §4.6).

Owner decisions binding these tests (quoted):
- AGENTS.md: "LangGraph node names are a public contract (pending interrupts reference them).
  Renaming or removing a node requires a migration note in `plan.md §4.6`."
- mandate (2026-12-19): "node names are a public contract (new nodes listed in plan §4.6; none
  renamed)".
- m5b-plan §4.1: GRAPH_VERSION `1.1 -> 1.2` (MINOR: nodes and fields added, old checkpoints
  resumable).

Interfaces fixed here for the implementer:
- `agent.graph.NODE_NAMES` keeps the M5a names in their order and adds `request_approval`,
  `await_approval`, `revalidate`, `execute_actions`, `escalate`; each node module
  `agent.nodes.<name>` has `NAME`.
- `agent.graph.route_after_await_approval(state)` reads `state["approval_outcome"]`
  (`approved` | `rejected` | `taken_over`) and returns the next node name.
- `agent.graph.route_after_risk_gate(state)` keeps routing a review reason to its node:
  `escalation_required` -> `escalate`; `action_blocked`, `agent_not_actionable`,
  `approval_pending`, `invalid_proposal` -> `human_review`; nothing proposed and no reason ->
  `update_ticket`. The split between `request_approval` and `execute_actions` needs the gate
  outcomes, which the plan keeps in the state without naming the field; the integration tests
  assert it through the graph (test_m54c_approval_graph_pg.py).
- `agent.sop.keys.idempotency_key(..., round: int = 0)`: round 0 = the M5a key unchanged.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

REPO = Path(__file__).resolve().parents[3]
PLAN = REPO / "specs" / "001-support-agent" / "plan.md"
MCP_TOOLS = REPO / "specs" / "001-support-agent" / "contracts" / "mcp-tools.md"
M5A_NODES = (
    "normalize",
    "guard_input",
    "identify_sender",
    "close_silently",
    "classify",
    "human_triage",
    "plan_subtasks",
    "run_sop",
    "risk_gate",
    "human_review",
    "update_ticket",
)
NEW_NODES = ("request_approval", "await_approval", "revalidate", "execute_actions", "escalate")
TYPED_CODES = (
    "token_required",
    "token_invalid",
    "token_expired",
    "token_lifetime",
    "token_already_used",
    "scope_mismatch",
    "approvers_not_covered",
    "distinct_approvers",
    "version_conflict",
    "in_progress",
    "busy",
    "idempotency_key_reuse",
)


def mod(name: str) -> Any:
    return importlib.import_module(name)


# --- T-GRAPH-2 ---
M61_NODES = ("draft_reply", "guard_output", "send_gate", "send_reply")  # M6.1, graph 1.3


def test_node_names_keep_every_m5a_name_in_order_and_add_the_five_new_ones() -> None:
    """M6.1 (graph 1.3) added four more (tests/unit/agent/test_m61_drafting_contract.py); the
    M5.4c five and the M5a names are unchanged."""
    names = tuple(mod("agent.graph").NODE_NAMES)
    assert tuple(n for n in names if n in M5A_NODES) == M5A_NODES  # none removed or renamed
    assert set(names) - set(M5A_NODES) == set(NEW_NODES) | set(M61_NODES)
    assert len(names) == len(M5A_NODES) + len(NEW_NODES) + len(M61_NODES) == len(set(names))


@pytest.mark.parametrize("name", NEW_NODES)
def test_each_new_node_module_names_itself(name: str) -> None:
    assert name == mod(f"agent.nodes.{name}").NAME


def test_graph_version_is_1_3() -> None:
    """1.2 until M6.1 (the drafter's four nodes); a 1.2 run keeps its routes under 1.3."""
    assert mod("agent.pipeline").GRAPH_VERSION == "1.3"


def test_the_compiled_graph_has_exactly_these_nodes() -> None:
    drawn = mod("agent.graph").build_graph().get_graph()
    nodes = {n for n in drawn.nodes if not n.startswith("__")}
    assert nodes == set(mod("agent.graph").NODE_NAMES)


def test_plan_46_lists_the_five_new_public_node_names() -> None:
    text = (REPO / "specs" / "001-support-agent" / "plan.md").read_text(encoding="utf-8")
    start = text.index("### 4.6 Graph versioning")
    section = text[start : text.index("\n## ", start)]
    for name in NEW_NODES:
        assert name in section, f"plan.md 4.6 does not list the node {name!r}"
    assert "1.2" in section  # the new graph version is recorded there


@pytest.mark.parametrize("code", TYPED_CODES)
def test_the_mcp_contract_lists_every_typed_error_code(code: str) -> None:
    """plan §12: contracts/mcp-tools.md gains the closed set of `details.code` values."""
    text = MCP_TOOLS.read_text(encoding="utf-8")
    assert "details.code" in text, "the contract does not describe the typed `details.code`"
    assert code in text[text.index("details.code") :]


# --- T-GRAPH-1: the edges of §4.2 ---
EDGES = [
    ("run_sop", "risk_gate"),
    ("run_sop", "human_review"),  # no proposal and an SOP review reason: the M5a route
    ("risk_gate", "update_ticket"),  # nothing proposed
    ("risk_gate", "human_review"),  # block / SOP reason / invalid proposal / not actionable
    ("risk_gate", "escalate"),  # any escalate
    ("risk_gate", "request_approval"),  # some approval, or an auto outcome on R2/R3
    ("risk_gate", "execute_actions"),  # every action auto AND tier R1
    ("request_approval", "await_approval"),
    ("await_approval", "revalidate"),
    ("await_approval", "human_review"),  # rejected, taken over
    ("revalidate", "execute_actions"),  # unchanged
    ("revalidate", "risk_gate"),  # changed, still approvable (round + 1)
    ("revalidate", "human_review"),  # not actionable, blocked, rounds exceeded
    ("revalidate", "escalate"),  # the fresh verdict is escalate
    ("execute_actions", "execute_actions"),  # the next action
    ("execute_actions", "revalidate"),  # follow-up, conflict, token expired or spent (rebuild)
    ("execute_actions", "human_review"),  # all ok (reply_required), refused, unconfirmed
    ("escalate", "update_ticket"),
    ("human_review", "update_ticket"),
    ("update_ticket", "__end__"),
]


@pytest.mark.parametrize(("source", "target"), EDGES)
def test_the_compiled_graph_has_the_edge(source: str, target: str) -> None:
    drawn = mod("agent.graph").build_graph().get_graph()
    assert (source, target) in {(e.source, e.target) for e in drawn.edges}


def test_no_edge_goes_straight_to_execute_actions_except_from_the_gate_and_revalidate() -> None:
    """A write is reachable only after the gate (auto R1) or after a revalidated approval."""
    drawn = mod("agent.graph").build_graph().get_graph()
    sources = {e.source for e in drawn.edges if e.target == "execute_actions"}
    assert sources == {"risk_gate", "revalidate", "execute_actions"}


def test_await_approval_is_entered_only_from_request_approval() -> None:
    drawn = mod("agent.graph").build_graph().get_graph()
    assert {e.source for e in drawn.edges if e.target == "await_approval"} == {"request_approval"}


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [("approved", "revalidate"), ("rejected", "human_review"), ("taken_over", "human_review")],
)
def test_route_after_await_approval(outcome: str, expected: str) -> None:
    route = mod("agent.graph").route_after_await_approval
    state = {"ticket_id": "t", "message_id": "m", "approval_outcome": outcome}
    assert route(state) == expected


@pytest.mark.parametrize("outcome", [None, "", "pending", "APPROVED", "expired"])
def test_route_after_await_approval_fails_closed(outcome: str | None) -> None:
    """Anything but a decided outcome never reaches `revalidate` -> `execute_actions`."""
    route = mod("agent.graph").route_after_await_approval
    state = {"ticket_id": "t", "message_id": "m", "approval_outcome": outcome}
    assert route(state) == "human_review"


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("escalation_required", "escalate"),
        ("action_blocked", "human_review"),
        ("agent_not_actionable", "human_review"),
        ("approval_pending", "human_review"),
        ("invalid_proposal", "human_review"),
    ],
)
def test_route_after_risk_gate_sends_a_review_reason_to_its_node(
    reason: str, expected: str
) -> None:
    route = mod("agent.graph").route_after_risk_gate
    state = {"ticket_id": "t", "message_id": "m", "review_reason": reason, "proposed_actions": []}
    assert route(state) == expected


def test_route_after_risk_gate_with_nothing_proposed_goes_to_update_ticket() -> None:
    route = mod("agent.graph").route_after_risk_gate
    assert route({"ticket_id": "t", "message_id": "m", "proposed_actions": []}) == "update_ticket"


def test_a_legacy_1_1_run_never_enters_the_approval_nodes() -> None:
    """T-RES-9, routing half: a run labelled 1.1 is routed by the M5a rule (human review on a
    review reason, else update_ticket), whatever the gate decided (plan §4.1)."""
    route = mod("agent.graph").route_after_risk_gate
    base = {"ticket_id": "t", "message_id": "m", "graph_version": "1.1"}
    assert route({**base, "review_reason": "action_proposed"}) == "human_review"
    assert route({**base, "proposed_actions": []}) == "update_ticket"


# --- T-KEY-1 ---
def key(**over: Any) -> str:
    args: dict[str, Any] = {
        "ticket_id": "00000000-0000-0000-0000-000000000001",
        "message_id": "00000000-0000-0000-0000-000000000002",
        "subtask_ordinal": 0,
        "action_type": "issue_credit_note",
        "entity_id": "SO-2026-01842",
    }
    args.update(over)
    return str(mod("agent.sop.keys").idempotency_key(**args))


def test_round_zero_is_the_m5a_key() -> None:
    encoded = json.dumps(
        [
            "harborline.sop.idempotency.v1",
            "00000000-0000-0000-0000-000000000001",
            "00000000-0000-0000-0000-000000000002",
            0,
            "issue_credit_note",
            "SO-2026-01842",
        ],
        ensure_ascii=True,
        separators=(",", ":"),
    )
    m5a = hashlib.sha256(encoded.encode("ascii")).hexdigest()
    assert key() == m5a == key(round=0)  # no `round` argument = round 0: the M5a formula


def test_rounds_differ_and_stay_stable() -> None:
    keys = [key(round=r) for r in range(5)]
    assert len(set(keys)) == 5
    assert all(len(k) == 64 and int(k, 16) >= 0 for k in keys)
    assert keys == [key(round=r) for r in range(5)]


ids = st.uuids().map(str)
types = st.sampled_from(["issue_credit_note", "issue_refund", "create_claim", "cancel_order"])
entities = st.text(alphabet="SO-0123456789", min_size=3, max_size=14)


@given(
    ticket=ids,
    message=ids,
    ordinal=st.integers(0, 5),
    action=types,
    entity=entities,
    r1=st.integers(0, 6),
    r2=st.integers(0, 6),
)
def test_distinct_rounds_give_distinct_keys_for_the_same_action(
    ticket: str, message: str, ordinal: int, action: str, entity: str, r1: int, r2: int
) -> None:
    common: dict[str, Any] = {
        "ticket_id": ticket,
        "message_id": message,
        "subtask_ordinal": ordinal,
        "action_type": action,
        "entity_id": entity,
    }
    a, b = key(**common, round=r1), key(**common, round=r2)
    assert (a == b) == (r1 == r2)


@given(
    ticket=ids,
    message=ids,
    ordinal=st.integers(0, 5),
    other=st.integers(0, 5),
    action=types,
    entity=entities,
    r=st.integers(0, 6),
)
def test_a_key_changes_with_every_part_of_the_action(
    ticket: str, message: str, ordinal: int, other: int, action: str, entity: str, r: int
) -> None:
    base: dict[str, Any] = {
        "ticket_id": ticket,
        "message_id": message,
        "subtask_ordinal": ordinal,
        "action_type": action,
        "entity_id": entity,
    }
    k = key(**base, round=r)
    assert k == key(**base, round=r)
    if other != ordinal:
        assert k != key(**{**base, "subtask_ordinal": other}, round=r)
    assert k != key(**{**base, "entity_id": entity + "x"}, round=r)


# --- D4 (agent decision 40, m5b-plan §4.2): one invalid action, valid siblings gated too -------
def d4_state(**over: Any) -> dict[str, Any]:
    valid = {
        "action_type": "cancel_order",
        "tier": "R2",
        "so_no": "SO-2026-01842",
        "sop_ordinal": 0,
    }
    return {
        "ticket_id": "t",
        "message_id": "m",
        "graph_version": "1.2",
        "sop_results": [{"sop_id": "SOP-ORD-03", "verdict": None, "review_reason": None}],
        "proposed_actions": [valid],  # the invalid sibling was dropped by sop_propose
        "review_reason": "invalid_proposal",
        **over,
    }


def test_d4_the_valid_sibling_is_gated_and_never_auto_executed() -> None:
    risk = mod("agent.nodes.risk_gate")
    state = d4_state()
    (action,) = state["proposed_actions"]
    decision = risk.decide(action, state)
    assert decision.outcome in {"approval", "block", "escalate"}  # decided, not skipped


def test_d4_an_invalid_proposal_wins_over_an_approval_and_nothing_is_executed() -> None:
    risk, graph = mod("agent.nodes.risk_gate"), mod("agent.graph")
    state = d4_state()
    (action,) = state["proposed_actions"]
    decisions = [risk.decide(action, state)]
    reason = risk.gate_reason(state, decisions)
    if decisions[0].outcome == "block":
        assert reason == "action_blocked"  # the most severe reason
    else:
        assert reason == "invalid_proposal"
    routed = graph.route_after_risk_gate({**state, "review_reason": reason})
    assert routed == "human_review"  # never request_approval or execute_actions


def test_d4_an_invalid_proposal_with_an_escalating_sibling_escalates() -> None:
    risk = mod("agent.nodes.risk_gate")
    escalate = mod("policy.gate").GateDecision(
        outcome="escalate", approvers=frozenset(), reasons=("x",)
    )
    assert risk.gate_reason(d4_state(), [escalate]) == "escalation_required"
