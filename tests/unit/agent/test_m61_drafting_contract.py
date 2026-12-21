# ruff: noqa: E501, PT018
"""M6.1: the graph contract of the drafter (m6-plan "M6.1 drafter on the reasoning model", plan.md
§4.6, AGENTS.md "LangGraph node names are a public contract").

Owner rulings (quoted):
- AGENTS.md: "Renaming or removing a node requires a migration note in `plan.md §4.6`."
- m6-plan: "Graph: new nodes `draft_reply`, `guard_output`, `send_gate` and `send_reply`. Added
  only, nothing renamed; GRAPH_VERSION becomes 1.3, with a §4.6 note."
- m6-plan: "Where drafting enters: after `risk_gate` when nothing is proposed; after
  `execute_actions` succeeds; before `request_approval`, so the request carries `draft_reply`; on
  `needs_info`, as a clarifying question, with status `awaiting_customer`; after a rejection, as a
  decline held for the reviewer; never on an escalated or taken-over ticket."
- the task: "In-flight threads of 1.2 resume (adding nodes is safe; new state fields have
  defaults)": a run whose state says a version below 1.3 keeps the 1.2 routes (nothing drafted).

Interfaces fixed here (see also fakes/m61_env.py): `agent.graph.route_after_draft_reply`,
`route_after_guard_output`, `route_after_send_gate`; state fields `draft`, `reply_hold`.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
PLAN = REPO / "specs" / "001-support-agent" / "plan.md"
PROMPT = REPO / "packages" / "agent" / "prompts" / "draft_reply.md"
OLD_NODES = (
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
    "request_approval",
    "await_approval",
    "revalidate",
    "execute_actions",
    "escalate",
)
NEW_NODES = ("draft_reply", "guard_output", "send_gate", "send_reply")
T, M = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"


def mod(name: str) -> Any:
    return importlib.import_module(name)


def state(version: str = "1.3", **kw: Any) -> dict[str, Any]:
    return {"ticket_id": T, "message_id": M, "graph_version": version, **kw}


# --- node names ----------------------------------------------------------------------------------
def test_node_names_keep_every_old_name_in_order_and_add_the_four_new_ones() -> None:
    names = tuple(mod("agent.graph").NODE_NAMES)
    assert tuple(n for n in names if n in OLD_NODES) == OLD_NODES  # none removed or renamed
    assert set(names) - set(OLD_NODES) == set(NEW_NODES)
    assert len(names) == len(set(names)) == len(OLD_NODES) + len(NEW_NODES)


@pytest.mark.parametrize("name", NEW_NODES)
def test_each_new_node_module_names_itself(name: str) -> None:
    assert name == mod(f"agent.nodes.{name}").NAME


def test_graph_version_is_1_3() -> None:
    assert mod("agent.pipeline").GRAPH_VERSION == "1.3"


def test_a_1_2_checkpoint_resumes_under_1_3_because_the_major_is_the_same() -> None:
    pipeline = mod("agent.pipeline")
    assert pipeline.major("1.2") == pipeline.major(pipeline.GRAPH_VERSION) == "1"


def test_the_compiled_graph_has_exactly_these_nodes() -> None:
    drawn = mod("agent.graph").build_graph().get_graph()
    assert {n for n in drawn.nodes if not n.startswith("__")} == set(mod("agent.graph").NODE_NAMES)


def test_plan_46_lists_the_four_new_public_node_names_and_the_version() -> None:
    text = PLAN.read_text(encoding="utf-8")
    start = text.index("### 4.6 Graph versioning")
    section = text[start : text.index("\n## ", start)]
    for name in NEW_NODES:
        assert name in section, f"plan.md 4.6 does not list the node {name!r}"
    assert "1.3" in section and "M6.1" in section


def test_a_fresh_run_starts_with_no_draft_and_no_hold() -> None:
    fresh = mod("agent.pipeline").initial_state(T, M, graph_version="1.3")
    assert fresh["draft"] is None and fresh["reply_hold"] is None


# --- the prompt ------------------------------------------------------------------------------------
def test_the_draft_reply_prompt_has_a_version_header_and_loads() -> None:
    import re

    first = PROMPT.read_text(encoding="utf-8").splitlines()[0]
    assert re.fullmatch(r"<!--\s*version:\s*\S.*?\s*-->", first.strip()), first
    prompt = mod("agent.prompt_files").load_prompt("draft_reply")
    assert prompt.name == "draft_reply" and prompt.version and prompt.text


def test_the_prompt_names_the_wrappers_and_the_tag_grammar_but_holds_no_buyer_text() -> None:
    text = mod("agent.prompt_files").load_prompt("draft_reply").text
    for needle in ("untrusted_email", "untrusted_tool_result", "retrieved_document"):
        assert needle in text
    for tag in ("[tool:", "[kb:", "[language:", "[subtask:"):
        assert tag in text, f"the prompt does not explain the tag {tag!r}"


# --- the edges ---------------------------------------------------------------------------------------
EDGES = [
    ("risk_gate", "draft_reply"),  # nothing proposed, waiting actions, a rejected verdict
    ("run_sop", "draft_reply"),  # needs_info / unverified_sender / unverified_recipient
    ("execute_actions", "draft_reply"),  # after the actions succeeded
    ("await_approval", "draft_reply"),  # after a rejection: a decline held for the reviewer
    ("draft_reply", "guard_output"),
    ("draft_reply", "human_review"),  # no_grounding, kb_unavailable, model_unavailable, ...
    ("guard_output", "request_approval"),  # the approval request carries the guarded draft
    ("guard_output", "send_gate"),
    ("send_gate", "send_reply"),  # M6.3: taken when the gate lets the reply through
    ("send_gate", "human_review"),
    ("send_reply", "update_ticket"),
    ("update_ticket", "__end__"),
]


@pytest.mark.parametrize(("source", "target"), EDGES)
def test_the_compiled_graph_has_the_edge(source: str, target: str) -> None:
    drawn = mod("agent.graph").build_graph().get_graph()
    assert (source, target) in {(e.source, e.target) for e in drawn.edges}


def test_draft_reply_is_entered_only_from_the_four_entry_points_and_the_guards_redraft() -> None:
    drawn = mod("agent.graph").build_graph().get_graph()
    sources = {e.source for e in drawn.edges if e.target == "draft_reply"}
    # never from `escalate`, `human_review`, `identify_sender` ...: nothing is drafted for them;
    # M6.2b adds the one redraft of `guard_output` (tests/unit/agent/test_m62b_guard_pure.py)
    assert sources == {"risk_gate", "run_sop", "execute_actions", "await_approval", "guard_output"}


def test_a_reply_can_only_be_sent_through_the_send_gate() -> None:
    drawn = mod("agent.graph").build_graph().get_graph()
    assert {e.source for e in drawn.edges if e.target == "send_reply"} == {"send_gate"}
    # guard_output runs before send_gate; nothing skips it
    assert {e.source for e in drawn.edges if e.target == "send_gate"} == {"guard_output"}


def test_old_edges_that_must_survive() -> None:
    drawn = mod("agent.graph").build_graph().get_graph()
    edges = {(e.source, e.target) for e in drawn.edges}
    for pair in [
        ("risk_gate", "human_review"),
        ("risk_gate", "escalate"),
        ("risk_gate", "request_approval"),
        ("risk_gate", "execute_actions"),
        ("request_approval", "await_approval"),
        ("await_approval", "revalidate"),
        ("await_approval", "human_review"),  # taken over
        ("execute_actions", "human_review"),  # refused / unconfirmed
        ("escalate", "update_ticket"),
    ]:
        assert pair in edges, pair


# --- the routes of a 1.3 run ------------------------------------------------------------------------
class TestRoutesOf13:
    def test_nothing_proposed_goes_to_the_drafter(self) -> None:
        route = mod("agent.graph").route_after_risk_gate
        assert route(state(proposed_actions=[])) == "draft_reply"

    def test_actions_that_wait_for_an_approval_are_drafted_before_the_request(self) -> None:
        route = mod("agent.graph").route_after_risk_gate
        action = {"action_type": "issue_credit_note", "tier": "R3", "sop_ordinal": 0}
        decision = {"outcome": "needs_approval", "approvers": ["supervisor"], "reasons": []}
        got = route(state(proposed_actions=[action], gate_decisions=[decision]))
        assert got == "draft_reply"

    def test_actions_the_engine_rejected_are_drafted_as_a_decline(self) -> None:
        """features/03 "Policy engine, not the model, decides eligibility": every action blocked
        because the verdict is `reject` -> a decline explained from the policy (held; the run
        keeps `action_blocked` for a human)."""
        route = mod("agent.graph").route_after_risk_gate
        action = {"action_type": "issue_credit_note", "tier": "R3", "sop_ordinal": 0}
        reject = {"outcome": "block", "approvers": [], "reasons": ["verdict_reject"]}
        got = route(
            state(
                review_reason="action_blocked", proposed_actions=[action], gate_decisions=[reject]
            )
        )
        assert got == "draft_reply"
        other = {"outcome": "block", "approvers": [], "reasons": ["stale_version"]}
        mixed = route(
            state(
                review_reason="action_blocked",
                proposed_actions=[action, action],
                gate_decisions=[reject, other],
            )
        )
        assert mixed == "human_review"  # a block of another kind is for a human, not a letter

    @pytest.mark.parametrize(
        ("reason", "expected"),
        [
            ("escalation_required", "escalate"),
            ("action_blocked", "human_review"),
            ("agent_not_actionable", "human_review"),
            ("invalid_proposal", "human_review"),
        ],
    )
    def test_a_gate_reason_still_goes_to_its_node_without_a_draft(
        self, reason: str, expected: str
    ) -> None:
        route = mod("agent.graph").route_after_risk_gate
        assert route(state(review_reason=reason, proposed_actions=[])) == expected

    def test_an_all_auto_r1_run_still_executes_first(self) -> None:
        route = mod("agent.graph").route_after_risk_gate
        action = {"action_type": "create_claim", "tier": "R1", "sop_ordinal": 0}
        decision = {"outcome": "auto", "approvers": [], "reasons": []}
        assert route(state(proposed_actions=[action], gate_decisions=[decision])) == (
            "execute_actions"
        )

    def test_after_the_actions_ran_the_reply_is_drafted(self) -> None:
        route = mod("agent.graph").route_after_execute_actions
        assert route(state(review_reason="reply_required")) == "draft_reply"

    def test_a_refused_or_unconfirmed_execution_goes_to_a_human_without_a_draft(self) -> None:
        route = mod("agent.graph").route_after_execute_actions
        for reason in ("erp_unavailable", "action_blocked", "execution_refused"):
            assert route(state(review_reason=reason)) == "human_review"

    def test_a_rejection_is_drafted_as_a_decline_and_a_takeover_never(self) -> None:
        route = mod("agent.graph").route_after_await_approval
        assert route(state(approval_outcome="rejected")) == "draft_reply"
        assert route(state(approval_outcome="taken_over")) == "human_review"
        assert route(state(approval_outcome="approved")) == "revalidate"
        assert route(state(approval_outcome=None)) == "human_review"  # fails closed

    @pytest.mark.parametrize("reason", ["needs_info", "unverified_sender", "unverified_recipient"])
    def test_an_sop_reason_that_asks_or_declines_is_drafted(self, reason: str) -> None:
        route = mod("agent.graph").route_after_run_sop
        assert route(state(review_reason=reason, proposed_actions=[])) == "draft_reply"

    @pytest.mark.parametrize(
        "reason", ["step_budget_exceeded", "erp_unavailable", "model_unavailable"]
    )
    def test_an_sop_failure_goes_to_a_human_without_a_draft(self, reason: str) -> None:
        route = mod("agent.graph").route_after_run_sop
        assert route(state(review_reason=reason, proposed_actions=[])) == "human_review"

    def test_a_destination_hit_still_escalates(self) -> None:
        route = mod("agent.graph").route_after_run_sop
        assert route(state(review_reason="sanctions_hit")) == "escalate"

    def test_the_drafter_hands_over_to_the_guard_or_to_a_human(self) -> None:
        route = mod("agent.graph").route_after_draft_reply
        assert route(state()) == "guard_output"
        for reason in (
            "no_grounding",
            "kb_unavailable",
            "model_unavailable",
            "draft_failed",
            "agent_not_actionable",
        ):
            assert route(state(review_reason=reason)) == "human_review"

    def test_a_run_with_a_reason_that_asks_the_customer_still_reaches_the_guard(self) -> None:
        route = mod("agent.graph").route_after_draft_reply
        assert route(state(review_reason="needs_info")) == "guard_output"
        assert route(state(review_reason="unverified_sender")) == "guard_output"
        assert route(state(review_reason="reply_required")) == "guard_output"

    def test_the_guard_hands_over_to_the_request_while_the_actions_wait(self) -> None:
        route = mod("agent.graph").route_after_guard_output
        action = {"action_type": "issue_credit_note", "tier": "R3", "sop_ordinal": 0}
        waiting = state(
            proposed_actions=[action], approval_id=None, approval_outcome=None, executed_actions=[]
        )
        assert route(waiting) == "request_approval"

    def test_the_guard_hands_over_to_the_send_gate_after_execution_or_rejection(self) -> None:
        route = mod("agent.graph").route_after_guard_output
        action = {"action_type": "issue_credit_note", "tier": "R3", "sop_ordinal": 0}
        done = state(proposed_actions=[action], executed_actions=[{"action_type": "x"}])
        assert route(done) == "send_gate"
        rejected = state(proposed_actions=[action], approval_outcome="rejected")
        assert route(rejected) == "send_gate"
        assert route(state(proposed_actions=[])) == "send_gate"

    def test_the_send_gate_sends_or_hands_a_held_reply_to_a_person(self) -> None:
        route = mod("agent.graph").route_after_send_gate
        hold = {"reason": "autonomy_review"}
        # M6.3: no hold -> the reply is sent
        assert route(state(reply_hold=None)) == "send_reply"
        # a held reply with the run's own reason goes to a person
        assert route(state(reply_hold=hold, review_reason="reply_required")) == "human_review"
        assert route(state(reply_hold=hold, review_reason="unverified_sender")) == "human_review"
        assert route(state(reply_hold=hold, review_reason=None)) == "human_review"
        # a held clarifying question also goes to a person: the gate's reason names why
        assert route(state(reply_hold=hold, review_reason="needs_info")) == "human_review"


# --- a 1.2 run keeps the 1.2 routes ---------------------------------------------------------------
class TestRoutesOf12:
    def test_nothing_proposed_still_ends_at_update_ticket(self) -> None:
        route = mod("agent.graph").route_after_risk_gate
        assert route(state("1.2", proposed_actions=[])) == "update_ticket"

    def test_the_other_1_2_routes_are_unchanged(self) -> None:
        graph = mod("agent.graph")
        assert graph.route_after_execute_actions(state("1.2", review_reason="reply_required")) == (
            "human_review"
        )
        assert graph.route_after_await_approval(state("1.2", approval_outcome="rejected")) == (
            "human_review"
        )
        for reason in ("needs_info", "unverified_sender"):
            got = graph.route_after_run_sop(state("1.2", review_reason=reason))
            assert got == "human_review"
