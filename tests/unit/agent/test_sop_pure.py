# ruff: noqa: PT018
"""Pure logic of the SOP subgraph (M5.2 part 1): allowlist, step budget, idempotency keys, the
risk gate's review reasons and the per-run state fields. Hypothesis where the task asks for it.

Interface fixed for the implementer:
- `agent.sop.allowlist`: `NO_ACCOUNT_TOOLS` (tools that return no account data: `get_product`,
  `search_products`, `get_fx_rate`; contracts/mcp-tools.md "Acting buyer") and
  `allowed_tools(spec, *, sender_verified) -> frozenset[str]` = the SOP's `read_tools` that are
  in `READ_ONLY_TOOLS` (plus `kb_search` when the SOP declares it); an unverified sender keeps
  only `NO_ACCOUNT_TOOLS` and `kb_search` (constitution IX: unverified senders get no account
  data). It never contains an action (a write tool).
- `agent.sop.keys.idempotency_key(*, ticket_id, message_id, subtask_ordinal, action_type,
  entity_id) -> str`: sha256 hex (64 chars) over an UNAMBIGUOUS encoding of the five parts
  (agent-state.md `ProposedAction.idempotency_key`; "derived deterministically from ticket and
  action", owner carry-over).
- `agent.sop.budget.Budget`: frozen dataclass `Budget.new(spec)`, `.tool_calls`, `.idle_turns`,
  `.allows_call()` (tool_calls < max_tool_calls), `.record(*, call_made, new_facts)` -> Budget
  (a call that was made OR refused counts; a turn without new facts adds one idle turn, a turn
  with new facts resets it) and `.idle_exceeded()` (idle_turns >= max_idle_turns).
- `agent.nodes.risk_gate`: `NAME = "risk_gate"`, `ACTION_PROPOSED`, `ESCALATION_REQUIRED`,
  `ACTION_BLOCKED` (the review reasons) and `review_reason(decisions) -> str | None` over
  `agent.risk.GateDecision`s: any `escalate` -> `escalation_required`; else any `block` ->
  `action_blocked`; else any `auto` or `approval` -> `action_proposed`; none -> None.
  Constitution I: the gate is code; M5a never executes the action, so `auto` and `approval`
  both go to a human (owner brief).
"""

from __future__ import annotations

import dataclasses
import importlib
import itertools
from typing import Any
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agent.risk import GateDecision
from agent.tools.mcp_caller import READ_ONLY_TOOLS
from policy.sops.intent_map import load_intent_map

NO_ACCOUNT = {"get_product", "search_products", "get_fx_rate"}
WRITE_TOOLS = {
    "send_document",
    "create_claim",
    "request_order_change",
    "cancel_order",
    "create_rma",
    "update_contact",
    "issue_credit_note",
    "issue_refund",
}
SOP_IDS = sorted(route.sop_id for route in load_intent_map().values())
ACTION_TYPES = sorted(WRITE_TOOLS)
text = st.text(min_size=1, max_size=40)


def mod(name: str) -> Any:
    return importlib.import_module(name)


def registry() -> Any:
    return mod("policy.sops.registry").default_sop_registry()


# --- allowlist --------------------------------------------------------------------------------
def test_no_account_tools_are_the_ones_without_account_data() -> None:
    assert set(mod("agent.sop.allowlist").NO_ACCOUNT_TOOLS) == NO_ACCOUNT
    assert NO_ACCOUNT <= READ_ONLY_TOOLS


@pytest.mark.parametrize("sop_id", SOP_IDS)
@pytest.mark.parametrize("verified", [True, False])
def test_the_allowlist_never_holds_a_write_tool_or_anything_outside_the_read_tools(
    sop_id: str, verified: bool
) -> None:
    spec = registry().get(sop_id)
    allowed = mod("agent.sop.allowlist").allowed_tools(spec, sender_verified=verified)
    assert isinstance(allowed, frozenset)
    assert allowed <= READ_ONLY_TOOLS | {"kb_search"}
    assert not allowed & WRITE_TOOLS
    assert not allowed & set(spec.actions)  # actions are never offered to a model
    assert "find_contact_by_email" not in allowed  # the worker's own lookup


@pytest.mark.parametrize("sop_id", SOP_IDS)
def test_a_verified_sender_gets_the_declared_read_tools(sop_id: str) -> None:
    spec = registry().get(sop_id)
    allowed = mod("agent.sop.allowlist").allowed_tools(spec, sender_verified=True)
    assert allowed == frozenset(spec.read_tools) & (READ_ONLY_TOOLS | {"kb_search"})
    assert allowed == frozenset(spec.read_tools)  # the registry holds nothing else


@pytest.mark.parametrize("sop_id", SOP_IDS)
def test_an_unverified_sender_loses_every_account_tool(sop_id: str) -> None:
    spec = registry().get(sop_id)
    mine = mod("agent.sop.allowlist")
    allowed = mine.allowed_tools(spec, sender_verified=False)
    assert allowed <= NO_ACCOUNT | {"kb_search"}
    assert allowed == frozenset(spec.read_tools) & (NO_ACCOUNT | {"kb_search"})
    assert allowed <= mine.allowed_tools(spec, sender_verified=True)


# --- idempotency keys -------------------------------------------------------------------------
def key(**kw: Any) -> str:
    base: dict[str, Any] = {
        "ticket_id": "5b0a2a1e-8d5b-4c53-9b1e-0f3f6c9c1d11",
        "message_id": "0c6c1e7e-3a0a-4d79-8c57-6f2d3a9f7b22",
        "subtask_ordinal": 0,
        "action_type": "cancel_order",
        "entity_id": "SO-2026-01842",
    }
    base.update(kw)
    return str(mod("agent.sop.keys").idempotency_key(**base))


def test_the_key_is_a_sha256_hex_digest_within_the_tool_limit() -> None:
    k = key()
    assert len(k) == 64 and set(k) <= set("0123456789abcdef")
    assert 1 <= len(k) <= 200  # the tool's idempotency_key bound


@given(
    ticket=text,
    message=text,
    ordinal=st.integers(min_value=0, max_value=20),
    action=st.sampled_from(ACTION_TYPES),
    entity=text,
)
def test_the_key_is_deterministic(
    ticket: str, message: str, ordinal: int, action: str, entity: str
) -> None:
    args = {
        "ticket_id": ticket,
        "message_id": message,
        "subtask_ordinal": ordinal,
        "action_type": action,
        "entity_id": entity,
    }
    assert key(**args) == key(**args)


@given(other=text)
def test_the_key_differs_per_entity(other: str) -> None:
    if other != "SO-2026-01842":
        assert key(entity_id=other) != key()


@given(other=st.integers(min_value=1, max_value=50))
def test_the_key_differs_per_subtask(other: int) -> None:
    assert key(subtask_ordinal=other) != key(subtask_ordinal=0)


def test_the_key_differs_per_component() -> None:
    base = key()
    assert key(ticket_id="other-ticket") != base
    assert key(message_id="other-message") != base
    assert key(action_type="issue_refund") != base
    assert key(entity_id="SO-2026-01500") != base
    keys = {key(entity_id=f"SO-2026-{n:05d}") for n in range(200)}
    assert len(keys) == 200


@given(a=text, b=text, cut=st.integers(min_value=1, max_value=39))
def test_the_encoding_cannot_be_confused_across_field_boundaries(a: str, b: str, cut: int) -> None:
    joined = a + b
    left, right = joined[:cut], joined[cut:]
    if (left, right) != (a, b) and left and right:
        assert key(ticket_id=a, message_id=b) != key(ticket_id=left, message_id=right)


# --- budget -----------------------------------------------------------------------------------
def budget() -> Any:
    return mod("agent.sop.budget").Budget.new(registry().get("SOP-ORD-01"))


def test_a_new_budget_allows_calls_and_is_not_idle() -> None:
    b = budget()
    assert (b.tool_calls, b.idle_turns) == (0, 0)
    assert b.allows_call() is True and b.idle_exceeded() is False
    assert dataclasses.is_dataclass(b)
    with pytest.raises(dataclasses.FrozenInstanceError):
        b.tool_calls = 3  # pyright: ignore[reportAttributeAccessIssue]


def test_the_ninth_call_is_not_allowed() -> None:
    b = budget()
    for _ in range(8):
        assert b.allows_call()
        b = b.record(call_made=True, new_facts=True)
    assert b.tool_calls == 8
    assert b.allows_call() is False
    assert b.idle_exceeded() is False  # new facts every turn


def test_three_turns_without_new_facts_exhaust_the_budget() -> None:
    b = budget()
    b = b.record(call_made=True, new_facts=True)
    for expected_idle in (1, 2):
        b = b.record(call_made=True, new_facts=False)
        assert b.idle_turns == expected_idle and b.idle_exceeded() is False
    b = b.record(call_made=True, new_facts=False)
    assert b.idle_turns == 3 and b.idle_exceeded() is True


def test_new_facts_reset_the_idle_turns() -> None:
    b = budget().record(call_made=True, new_facts=False).record(call_made=True, new_facts=False)
    assert b.idle_turns == 2
    assert b.record(call_made=True, new_facts=True).idle_turns == 0


@given(turns=st.lists(st.tuples(st.booleans(), st.booleans()), max_size=30))
def test_budget_counters_follow_the_turns(turns: list[tuple[bool, bool]]) -> None:
    b = budget()
    for call_made, new_facts in turns:
        b = b.record(call_made=call_made, new_facts=new_facts)
    assert b.tool_calls == sum(1 for call_made, _ in turns if call_made)
    trailing = len(list(itertools.takewhile(lambda t: not t[1], reversed(turns))))
    assert b.idle_turns == trailing
    assert b.allows_call() == (b.tool_calls < 8)
    assert b.idle_exceeded() == (trailing >= 3)


@pytest.mark.parametrize("sop_id", SOP_IDS)
def test_the_budget_takes_its_limits_from_the_spec(sop_id: str) -> None:
    spec = registry().get(sop_id)
    b = mod("agent.sop.budget").Budget.new(spec)
    for _ in range(spec.max_tool_calls):
        b = b.record(call_made=True, new_facts=True)
    assert not b.allows_call()


# --- risk gate review reasons -----------------------------------------------------------------
def decision(outcome: str) -> GateDecision:
    return GateDecision(outcome=outcome, approvers=frozenset(), reasons=("x",))  # type: ignore[arg-type]


def test_the_risk_gate_node_has_its_public_name_and_reasons() -> None:
    gate = mod("agent.nodes.risk_gate")
    assert gate.NAME == "risk_gate"
    assert (gate.ACTION_PROPOSED, gate.ESCALATION_REQUIRED, gate.ACTION_BLOCKED) == (
        "action_proposed",
        "escalation_required",
        "action_blocked",
    )


def test_nothing_to_gate_leaves_the_ticket_alone() -> None:
    assert mod("agent.nodes.risk_gate").review_reason([]) is None


@pytest.mark.parametrize(
    ("outcomes", "reason"),
    [
        (["auto"], "action_proposed"),  # M5a executes nothing: a human sees it
        (["approval"], "action_proposed"),
        (["auto", "approval"], "action_proposed"),
        (["escalate"], "escalation_required"),
        (["block"], "action_blocked"),
        (["approval", "block"], "action_blocked"),
        (["approval", "escalate"], "escalation_required"),
        (["block", "escalate", "auto"], "escalation_required"),
    ],
)
def test_the_review_reason_of_the_gate_decisions(outcomes: list[str], reason: str) -> None:
    gate = mod("agent.nodes.risk_gate")
    assert gate.review_reason([decision(o) for o in outcomes]) == reason


@given(outcomes=st.lists(st.sampled_from(["auto", "approval", "escalate", "block"]), max_size=8))
def test_the_review_reason_is_the_most_severe_outcome(outcomes: list[str]) -> None:
    got = mod("agent.nodes.risk_gate").review_reason([decision(o) for o in outcomes])
    if "escalate" in outcomes:
        assert got == "escalation_required"
    elif "block" in outcomes:
        assert got == "action_blocked"
    elif outcomes:
        assert got == "action_proposed"
    else:
        assert got is None


# --- per-run state ----------------------------------------------------------------------------
def test_a_fresh_run_resets_the_sop_fields() -> None:
    state = mod("agent.pipeline").initial_state(uuid4(), uuid4(), graph_version="1.1")
    for name in ("sop_results", "proposed_actions"):
        assert name in state, f"initial_state does not reset {name!r} (owner: nothing leaks)"
        assert list(getattr(state[name], "value", state[name])) == []
    annotations = mod("agent.state").TicketState.__annotations__
    assert {"sop_results", "proposed_actions"} <= set(annotations)
