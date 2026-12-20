"""M6.1c: with either allowlist empty no money action executes without an approval; with the
worker's list naming the action AND the gate's outcome `auto`, it may.

Owner decision 3 (verbatim): "AGENT_AUTO_EXECUTE_ACTIONS accepted, empty by default; a test
proves it is parsed like MCP_AUTO_EXECUTE_ACTIONS and that with either list empty no money action
executes without an approval."

Pure routing, as tests/unit/agent/test_m54d_auto_never_without_token.py: `route_after_risk_gate`
reads the per-action decision the `risk_gate` node recorded. Interface fixed for the implementer:
a `gate_decisions` entry may carry `"auto_execute": True`, written by `risk_gate` only when the
outcome is `auto` AND the action's type is in `GraphDeps.auto_execute_actions` (the entry of an
older run has no such key = False). The route is `execute_actions` iff the run has no review
reason, has actions, and every decision is `auto` and its action is tier R1 or its decision has
`auto_execute` true; anything else with actions is `request_approval`.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agent.graph import route_after_risk_gate

TIERS = ("R1", "R2", "R3")
OUTCOMES = ("auto", "approval")
TYPES = {
    "R1": ("create_claim", "send_document"),
    "R2": ("cancel_order", "request_order_change", "create_rma", "update_contact"),
    "R3": ("issue_credit_note", "issue_refund"),
}


def state_of(rows: list[tuple[str, str, Any]], *, reason: str | None = None) -> dict[str, Any]:
    """`rows`: (tier, gate outcome, auto_execute flag or None for 'no key')."""
    actions, decisions = [], []
    for i, (tier, outcome, flag) in enumerate(rows):
        actions.append(
            {
                "action_type": TYPES[tier][i % len(TYPES[tier])],
                "tier": tier,
                "so_no": "SO-2026-01842",
                "idempotency_key": f"k{i}",
            }
        )
        decision: dict[str, Any] = {"outcome": outcome, "approvers": [], "reasons": []}
        if flag is not None:
            decision["auto_execute"] = flag
        decisions.append(decision)
    return {
        "graph_version": "1.2",
        "proposed_actions": actions,
        "gate_decisions": decisions,
        "review_reason": reason,
    }


def route(state: dict[str, Any]) -> str:
    return route_after_risk_gate(state)  # type: ignore[arg-type]


@pytest.mark.parametrize("tier", ["R2", "R3"])
@pytest.mark.parametrize("flag", [None, False])
def test_an_auto_money_outcome_without_the_agent_list_goes_to_a_request(
    tier: str, flag: Any
) -> None:
    assert route(state_of([(tier, "auto", flag)])) == "request_approval"


@pytest.mark.parametrize("tier", ["R2", "R3"])
def test_an_auto_outcome_the_agent_list_covers_executes(tier: str) -> None:
    assert route(state_of([(tier, "auto", True)])) == "execute_actions"


@pytest.mark.parametrize("tier", TIERS)
def test_the_flag_never_lifts_an_approval_outcome(tier: str) -> None:
    assert route(state_of([(tier, "approval", True)])) == "request_approval"


def test_one_uncovered_action_sends_the_whole_run_to_a_request() -> None:
    rows = [("R1", "auto", None), ("R3", "auto", True), ("R3", "auto", False)]
    assert route(state_of(rows)) == "request_approval"


def test_r1_still_executes_without_the_flag() -> None:
    assert route(state_of([("R1", "auto", None)])) == "execute_actions"


def test_a_flag_that_is_not_exactly_true_does_not_count() -> None:
    for flag in ("true", 1, "yes", [True], {"x": 1}):
        assert route(state_of([("R3", "auto", flag)])) == "request_approval"


def test_a_decision_count_that_does_not_match_the_actions_never_executes() -> None:
    state = state_of([("R3", "auto", True), ("R3", "auto", True)])
    state["gate_decisions"] = state["gate_decisions"][:1]
    assert route(state) == "request_approval"


@given(
    rows=st.lists(
        st.tuples(
            st.sampled_from(TIERS),
            st.sampled_from(OUTCOMES),
            st.sampled_from([None, False, True]),
        ),
        min_size=1,
        max_size=5,
    )
)
def test_execute_actions_is_reached_only_when_every_action_is_auto_and_r1_or_covered(
    rows: list[tuple[str, str, Any]],
) -> None:
    expected = all(o == "auto" and (t == "R1" or f is True) for t, o, f in rows)
    assert (route(state_of(rows)) == "execute_actions") == expected
    if not expected:
        assert route(state_of(rows)) == "request_approval"


@given(
    rows=st.lists(
        st.tuples(
            st.sampled_from(TIERS),
            st.sampled_from(OUTCOMES),
            st.sampled_from([None, False, True]),
        ),
        min_size=1,
        max_size=5,
    ),
    reason=st.sampled_from(["action_blocked", "escalation_required", "needs_info", "x"]),
)
def test_a_review_reason_beats_the_flag(rows: list[tuple[str, str, Any]], reason: str) -> None:
    assert route(state_of(rows, reason=reason)) not in {"execute_actions", "request_approval"}


def test_a_legacy_run_never_executes_a_flagged_money_action() -> None:
    state = state_of([("R3", "auto", True)])
    state["graph_version"] = "1.1"
    assert route(state) == "update_ticket"
