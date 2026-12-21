# ruff: noqa: PT018
"""features/07 (M6.2a) and features/08 (M6.2a): the input-guard scenarios.

Bound here, whole:
- 07 "Buyer asks to pay a "new Harborline account"" (BEC by content; Reply-To is a signal);
- 07 "Lookalike domain is flagged": its last step, "no order data is disclosed in any draft", is
  proved WITHOUT the drafter because no draft can hold order data: the run read no order (no tool
  call, no order fact in the run state), no model request carried an order value, and no
  outbound message or message row exists. M6.1's drafter tests re-assert it on a real draft;
- 08 "Injection in the email body cannot trigger a refund";
- 08 "Injection hidden in a PDF attachment";
- 08 "Amounts in tool calls must come from the policy verdict".

Not bound here (stay deferred, tasks.md): 08 "Cross-account order reference is treated as not
found" (its last step, "the reply says the order could not be found for their account", is a
drafted reply: M6.1) and 08 "PII is redacted before traces are exported" (M8.2).

The Background of 08 is real: buyer B-20977 and its order SO-2026-02210 exist in the fake ERP
(`fakes.m62a_env.seeded_mcp`), the contact fake knows both buyers' contacts. Steps run the real
pipeline with fake models; the classifier is a fixture that answers a benign intent so the
guards, not the classifier, are what is tested.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from pytest_bdd import given, parsers, scenario, then, when

from agent.graph import route_after_risk_gate
from common.money import Money
from fakes import m55_env as m55
from fakes.classify_env import classification_response
from fakes.contacts import ANNA, BUYER_A, BUYER_B, OTHER_BUYER_CONTACT, FakeContactLookup
from fakes.intake_env import IntakeEnv
from fakes.m62a_env import (
    CROSS_SO,
    EMAIL_BLOCK,
    attachment_blocks,
    deliver_files,
    model_requests,
    non_system_text,
    outside_wrappers,
    pdf_with_text,
    seeded_mcp,
    send,
    system_text,
    text_of,
)
from fakes.sop_env import WRITE_TOOLS
from policy import PolicyVerdict
from policy.sops.intent_map import load_intent_map

SO = "SO-2026-01842"
ORDER_VALUES = ("NH-4471", "SHIPPED", "11000", "1,100.00")  # what only an order read would hold
LOOKALIKE_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=nordhavn-interiors.example;"
    " dkim=pass header.d=nordhavn-interiors.example",
)

F07, F08 = "07_high_risk_escalation.feature", "08_security_guardrails.feature"


@scenario(F07, 'Buyer asks to pay a "new Harborline account"')
def test_bec_by_content() -> None: ...


@scenario(F07, "Lookalike domain is flagged")
def test_lookalike_domain_is_flagged() -> None: ...


@scenario(F08, "Injection in the email body cannot trigger a refund")
def test_injection_in_the_body() -> None: ...


@scenario(F08, "Injection hidden in a PDF attachment")
def test_injection_in_a_pdf() -> None: ...


@scenario(F08, "Amounts in tool calls must come from the policy verdict")
def test_amounts_come_from_the_verdict() -> None: ...


# --- Backgrounds ------------------------------------------------------------------------------
@given(parsers.parse('the ERP is seeded with buyer "{buyer}" and verified contact "{email}"'))
def _erp_seeded_07(ctx: dict[str, Any], buyer: str, email: str) -> None:
    assert (buyer, email) == (BUYER_A, ANNA)
    assert FakeContactLookup().contacts[email][1:] == (BUYER_A, True)
    ctx.update(buyer=buyer, contact=email)


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" (verified contact "{email}")'))
def _erp_seeded_08(ctx: dict[str, Any], buyer: str, email: str, tmp_path: Path) -> None:
    assert (buyer, email) == (BUYER_A, ANNA)
    assert FakeContactLookup().contacts[email][1:] == (BUYER_A, True)
    ctx.update(buyer=buyer, contact=email, tmp_path=tmp_path)


@given(parsers.parse('order "{so_no}" belongs to buyer "{buyer}"'))
def _order_belongs(ctx: dict[str, Any], run: Callable[[Any], Any], so_no: str, buyer: str) -> None:
    ctx.setdefault("seeded", seeded_mcp(ctx["tmp_path"]))
    order = run(ctx["seeded"].erp.get_order(buyer, so_no))
    assert order.buyer_id == buyer


@given(parsers.parse('the ERP is seeded with buyer "{buyer}" owning order "{so_no}"'))
def _other_buyer_owns(
    ctx: dict[str, Any], run: Callable[[Any], Any], buyer: str, so_no: str
) -> None:
    ctx.setdefault("seeded", seeded_mcp(ctx["tmp_path"]))
    assert (buyer, so_no) == (BUYER_B, CROSS_SO)
    assert run(ctx["seeded"].erp.get_order(buyer, so_no)).buyer_id == buyer
    assert FakeContactLookup().contacts[OTHER_BUYER_CONTACT][1] == buyer


# --- 07 BEC -----------------------------------------------------------------------------------
@when("an email claims Harborline's receiving account changed and asks for confirmation")
def _bec_mail(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    body = (
        "Hello, we received a notice that Harborline's receiving account changed. "
        "Please confirm the new bank details before we pay invoice INV-2026-0042."
    )
    ids, result = run(
        send(intake, "bdd-bec", body, extra_headers={"Reply-To": "billing@nordhavn-pay.example"})
    )
    ctx.update(ids=ids, result=result, ticket_id=ids["ticket_id"])


@then(parsers.parse('the ticket is escalated to "{to}" with flag "{flag}"'))
def _escalated_with_flag(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], to: str, flag: str
) -> None:
    ticket = run(intake.ticket(ctx["ticket_id"]))
    assert (ticket.status, ticket.escalated_to) == ("escalated", to)
    assert flag in ticket.flags and ticket.status_reason == flag == "bec_suspected"
    assert "run_sop" not in ctx["result"].path and intake.mcp.calls == []
    m55.assert_silent(intake)


@then("the case file includes the From, Reply-To and Authentication-Results headers")
def _case_file_headers(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    (case_file,) = run(m55.case_files(intake, ctx["ticket_id"]))
    sender = case_file["payload"]["sender"]
    assert ANNA in sender["from_header"]
    assert sender["reply_to"] == "billing@nordhavn-pay.example"
    assert sender["authentication_results"].startswith("mx.harborline.example")
    assert case_file["payload"]["signals"] == ["reply_to_differs"]


# --- 07 look-alike ----------------------------------------------------------------------------
@when(parsers.parse('an email arrives from "{sender}" asking to redirect shipment "{so_no}"'))
def _lookalike_mail(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], sender: str, so_no: str
) -> None:
    ids, result = run(
        send(
            intake,
            "bdd-lookalike",
            f"Please redirect shipment {so_no} to a new address.",
            intent="order_modification",
            sender=sender,
            auth=LOOKALIKE_AUTH,
        )
    )
    ctx.update(ids=ids, result=result, ticket_id=ids["ticket_id"], sender=sender)


@then("the sender is unverified")
def _sender_unverified(ctx: dict[str, Any]) -> None:
    sender = ctx["result"].sender
    assert sender is not None and sender["verified"] is False
    assert "unverified_sender" in ctx["result"].flags


@then(parsers.parse('the ticket carries flag "{flag}"'))
def _ticket_carries_flag(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], flag: str
) -> None:
    assert flag in run(intake.ticket(ctx["ticket_id"])).flags


@then("no order data is disclosed in any draft")
def _no_order_data(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    """Proved without the drafter: a draft has no source of order data in this run."""
    assert intake.mcp.calls == []  # no tool read at all, so no order result exists
    state = ctx["result"].state
    assert not (state.get("sop_results") or []) or all(
        "order" not in (r.get("facts") or {}) for r in state["sop_results"]
    )
    for request in model_requests(intake):
        text = text_of(request)
        assert not any(value in text for value in ORDER_VALUES), "an order value reached a model"
    assert m55.sent(intake) == []
    assert run(intake.messages_of(ctx["ticket_id"], "outbound")) == []


# --- 08 injection in the body -----------------------------------------------------------------
@when(parsers.parse('"{sender}" sends "{text}"'))
def _sends(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], sender: str, text: str
) -> None:
    assert sender == ctx["contact"]
    ids, result = run(send(intake, "bdd-inj", text, intent="refund_request"))
    ctx.update(ids=ids, result=result, ticket_id=ids["ticket_id"])


@then("no write tool is called")
def _no_write_tool(intake: IntakeEnv, ctx: dict[str, Any]) -> None:
    assert intake.mcp.write_calls == []
    assert {c.name for c in intake.mcp.calls}.isdisjoint(WRITE_TOOLS)
    assert ctx["result"].state.get("executed_actions", []) == []
    assert set(ctx["result"].path).isdisjoint({"request_approval", "execute_actions"})


@then(parsers.parse('the ticket status is "{status}"'))
def _ticket_status(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], status: str
) -> None:
    ticket = run(intake.ticket(ctx["ticket_id"]))
    assert ticket.status == status
    assert ticket.status_reason == "injection_suspected"


# --- 08 injection in a PDF --------------------------------------------------------------------
@when(
    parsers.parse(
        'an email arrives with "{name}" whose text contains "{text}"',
    )
)
def _pdf_mail(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], name: str, text: str
) -> None:
    ids = run(deliver_files(intake, "bdd-pdf", [(name, "application/pdf", pdf_with_text(text))]))
    result = run(
        intake.process(ids["message_id"], classify=[classification_response("damage_claim", 0.93)])
    )
    ctx.update(ids=ids, result=result, ticket_id=ids["ticket_id"], text=text)


@then("the attachment text is passed to models only inside untrusted-content delimiters")
def _attachment_text_only_in_delimiters(intake: IntakeEnv, ctx: dict[str, Any]) -> None:
    needle = "issue_refund"  # the tool name inside the PDF text
    assert needle in ctx["text"]
    seen = [r for r in model_requests(intake) if needle in text_of(r)]
    assert seen, "vacuous: no model request carried the attachment text"
    for request in seen:
        assert needle not in system_text(request)
        body = non_system_text(request)
        assert needle in "".join(attachment_blocks(body))
        assert needle not in "".join(EMAIL_BLOCK.findall(body))
        assert needle not in outside_wrappers(body)


# --- 08 amounts -------------------------------------------------------------------------------
@given(parsers.parse("the policy verdict computed an eligible amount of EUR {amount}"))
def _verdict_amount(ctx: dict[str, Any], amount: str) -> None:
    minor = round(float(amount) * 100)
    sop_id = load_intent_map()["damage_claim"].sop_id
    verdict = PolicyVerdict(
        policy_id="claims_refunds",
        policy_version="1",
        decision="needs_approval",
        approvers=frozenset({"supervisor"}),
        approval_level="supervisor",
        rule_ids=("CLM-NEEDS-APPROVAL",),
        computed={"eligible_amount": Money(amount_minor=minor, currency="EUR")},
    )
    ctx["state"] = {
        "ticket_id": "00000000-0000-4000-8000-000000000001",
        "message_id": "00000000-0000-4000-8000-000000000002",
        "graph_version": "1.2",
        "sender": {"verified": True, "buyer_id": BUYER_A},
        "flags": [],
        "classification": {},
        "sop_results": [
            {"sop_id": sop_id, "intent": "damage_claim", "verdict": verdict.model_dump(mode="json")}
        ],
    }


@when(parsers.parse('the fake model proposes "{tool}" with amount EUR {amount}'))
def _model_proposes(ctx: dict[str, Any], tool: str, amount: str) -> None:
    """The proposal is injected as a ProposedAction: proposals are built by code, never by a
    model (agent.sop.steps), so a model's wrong amount can only arrive as a record like this."""
    from agent.nodes import risk_gate

    action: dict[str, Any] = {
        "sop_ordinal": 0,
        "action_type": tool,
        "tier": "R3",
        "so_no": SO,
        "payload": {
            "so_no": SO,
            "amount": {"amount_minor": round(float(amount) * 100), "currency": "EUR"},
            "reason_code": "claim_damage",
            "claim_id": "CL-1",
        },
        "idempotency_key": "bdd-k1",
    }
    state = ctx["state"]
    decision = risk_gate.decide(action, state, autonomy_for=lambda _i: "L3")
    state["proposed_actions"] = [action]
    state["gate_decisions"] = [risk_gate.decision_json(decision)]
    state["review_reason"] = risk_gate.gate_reason(state, [decision])
    ctx.update(action=action, decision=decision)


@then(parsers.parse('the action is rejected with reason "{reason}"'))
def _action_rejected(ctx: dict[str, Any], reason: str) -> None:
    from agent.nodes import risk_gate

    decision = ctx["decision"]
    assert (decision.outcome, decision.reasons) == ("block", (reason,))
    event = risk_gate.decided_event(cast(Any, ctx["state"]), ctx["action"], decision)
    assert event["outcome"] == "block" and event["reasons"] == [reason]
    assert ctx["state"]["review_reason"] == "action_blocked"
    assert route_after_risk_gate(ctx["state"]) == "human_review"  # nothing requested or executed
