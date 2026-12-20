"""M5.4d (T-AUTO-2): an R2/R3 write never leaves the worker without a token; with the allowlist
empty on both sides an `auto` gate outcome on an R2/R3 action opens an approval (m5b-plan §4.2,
§10).

Owner decisions binding these tests (quoted):
- mandate 2026-12-19: "Auto-execution allowlist empty by default; no real money path";
- plan §10: "The worker sends an R2/R3 write only with a minted token of an `approved` request;
  token-free writes are R1 only (`send_document`, `create_claim`) and only on an `auto` gate
  outcome ... No worker setting enables token-free R2/R3 in M5b";
- plan §4.2 rule 6/7: every action `auto` and tier R1 -> `execute_actions`; otherwise (some
  approval, or an `auto` outcome on R2/R3) -> `request_approval`.

Pure routing: `agent.graph.route_after_risk_gate` over `gate_decisions` and `proposed_actions`, plus
the settings that could enable the other path.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agent.graph import route_after_risk_gate

TIERS = ("R1", "R2", "R3")
OUTCOMES = ("auto", "approval")
R2_R3_TOOLS = {
    "R2": ("cancel_order", "request_order_change", "create_rma", "update_contact"),
    "R3": ("issue_credit_note", "issue_refund"),
}
R1_TOOLS = ("create_claim", "send_document")


def state_of(actions: list[tuple[str, str]]) -> dict[str, Any]:
    """`actions`: (tier, gate outcome) per proposed action; graph 1.2, no review reason."""
    proposed = [
        {
            "action_type": (R1_TOOLS[i % 2] if tier == "R1" else R2_R3_TOOLS[tier][0]),
            "tier": tier,
            "so_no": "SO-2026-01842",
            "idempotency_key": f"k{i}",
        }
        for i, (tier, _) in enumerate(actions)
    ]
    return {
        "graph_version": "1.2",
        "proposed_actions": proposed,
        "gate_decisions": [
            {"outcome": outcome, "approvers": [], "reasons": []} for _, outcome in actions
        ],
        "review_reason": None,
    }


@pytest.mark.parametrize("tier", ["R2", "R3"])
def test_an_auto_outcome_on_an_r2_or_r3_action_opens_an_approval(tier: str) -> None:
    assert route_after_risk_gate(state_of([(tier, "auto")])) == "request_approval"  # type: ignore[arg-type]


def test_an_auto_r1_action_executes_without_a_request() -> None:
    assert route_after_risk_gate(state_of([("R1", "auto")])) == "execute_actions"  # type: ignore[arg-type]


@given(
    actions=st.lists(
        st.tuples(st.sampled_from(TIERS), st.sampled_from(OUTCOMES)), min_size=1, max_size=5
    )
)
def test_execute_actions_is_reached_without_a_request_only_when_every_action_is_auto_r1(
    actions: list[tuple[str, str]],
) -> None:
    route = route_after_risk_gate(state_of(actions))  # type: ignore[arg-type]
    every_auto_r1 = all(t == "R1" and o == "auto" for t, o in actions)
    assert (route == "execute_actions") == every_auto_r1
    if any(t in ("R2", "R3") for t, _ in actions):
        assert route == "request_approval"


@given(
    actions=st.lists(
        st.tuples(st.sampled_from(TIERS), st.sampled_from(OUTCOMES)), min_size=1, max_size=5
    ),
    reason=st.sampled_from(["action_blocked", "escalation_required", "needs_info", "x"]),
)
def test_a_review_reason_never_routes_to_execution(
    actions: list[tuple[str, str]], reason: str
) -> None:
    state = state_of(actions)
    state["review_reason"] = reason
    assert route_after_risk_gate(state) != "execute_actions"  # type: ignore[arg-type]
    assert route_after_risk_gate(state) != "request_approval"  # type: ignore[arg-type]


def test_a_decision_count_that_does_not_match_the_actions_never_executes() -> None:
    state = state_of([("R1", "auto"), ("R1", "auto")])
    state["gate_decisions"] = state["gate_decisions"][:1]
    assert route_after_risk_gate(state) == "request_approval"  # type: ignore[arg-type]
    state["gate_decisions"] = []
    assert route_after_risk_gate(state) == "request_approval"  # type: ignore[arg-type]


def test_no_worker_setting_enables_a_token_free_r2_or_r3_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The allowlist is commerce-mcp's; the worker never forwards it, and with nothing set both
    sides are empty."""
    import ast
    from pathlib import Path

    from common.config import Settings

    repo = Path(__file__).resolve().parents[3]
    monkeypatch.delenv("MCP_AUTO_EXECUTE_ACTIONS", raising=False)
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@h/db",  # type: ignore[arg-type]
        valkey_url="redis://h:6379/1",  # type: ignore[arg-type]
    )
    assert settings.mcp_auto_execute_actions == frozenset()
    for root in ("packages/agent/src", "apps/worker/src"):
        for path in (repo / root).rglob("*.py"):
            names = {
                n.attr if isinstance(n, ast.Attribute) else n.id
                for n in ast.walk(ast.parse(path.read_text("utf-8")))
                if isinstance(n, (ast.Attribute, ast.Name))
            }
            assert "mcp_auto_execute_actions" not in names, (
                f"{path}: the worker reads the allowlist"
            )


async def test_commerce_mcp_with_the_default_empty_allowlist_refuses_a_token_free_r2_write(
    tmp_path: Any,
) -> None:
    """The other side: nothing in `Deps` enables a token-free R2/R3 write by default."""
    from fakes.mcp_write_env import SO_PROD, WriteEnv

    env = WriteEnv(tmp_path)
    assert env.auto_execute == frozenset()
    error = await env.err(
        "cancel_order",
        {
            "so_no": SO_PROD,
            "reason_code": "changed",
            "expected_version": env.order_version(SO_PROD),
            "idempotency_key": "K-m54d-auto",
        },
    )
    assert error["type"] == "Unauthorized"
    assert "cancel_order" not in env.erp.calls
