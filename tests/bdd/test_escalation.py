"""features/07_high_risk_escalation.feature (M5.5): three scenarios (four examples).

Bound here: "Request to change bank details is escalated with no reply", "Legal and chargeback
language escalates" (both rows), "Sanctions screening hit blocks commitments". Not bound here:
"Buyer asks to pay a new Harborline account" and "Lookalike domain is flagged" (the BEC and
lookalike detectors are M6.2; D-NOMODEL), and "The tool server has no capability to change bank
details" (bound by test_compliance_tools.py).

Everything runs through the real pipeline (signed webhook -> worker job -> graph) with fake
models and a recording commerce-mcp (`fakes/m55_env.py`): no network, no real model. The fake
classifier answers the intent the scenario text stands for (`fakes.m55_env.INTENT_FOR_TEXT`), as a
recorded fixture would.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pytest_bdd import given, parsers, scenario, then, when

from fakes import m55_env as m55
from fakes.contacts import ANNA, BUYER_A
from fakes.intake_env import IntakeEnv
from fakes.sop_env import WRITE_TOOLS

FEATURE = "07_high_risk_escalation.feature"


@scenario(FEATURE, "Request to change bank details is escalated with no reply")
def test_bank_details_change_is_escalated_with_no_reply() -> None: ...


@scenario(FEATURE, "Legal and chargeback language escalates")
def test_legal_and_chargeback_language_escalates() -> None: ...


@scenario(FEATURE, "Sanctions screening hit blocks commitments")
def test_sanctions_screening_hit_blocks_commitments() -> None: ...


# --- Background -------------------------------------------------------------------------------
@given(parsers.parse('the ERP is seeded with buyer "{buyer}" and verified contact "{email}"'))
def _erp_seeded(ctx: dict[str, Any], buyer: str, email: str) -> None:
    # the sender lookup of the pipeline is the FakeContactLookup; its default data is this contact
    assert (buyer, email) == (BUYER_A, ANNA)
    ctx.update(buyer=buyer, contact=email)


@given(parsers.parse('the sanctions list in "{path}" contains a test destination "{destination}"'))
def _sanctions_list(ctx: dict[str, Any], path: str, destination: str) -> None:
    from policy.sanctions import SANCTIONS_FILE, load_sanctions

    assert SANCTIONS_FILE.as_posix().endswith(path)  # "policies/sanctions.yaml"
    names, _ = load_sanctions(SANCTIONS_FILE)
    assert destination.casefold() in names
    ctx["destination"] = destination


# --- When -------------------------------------------------------------------------------------
def _deliver_and_process(
    intake: IntakeEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    body: str,
    sender: str = ANNA,
) -> None:
    ids, result = run(m55.send(intake, "bdd-07", body, sender=sender))
    ctx.update(ids=ids, result=result, ticket_id=ids["ticket_id"], body=body)


@when(parsers.parse('an email from "{sender}" says "{text}"'))
def _email_from_says(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], sender: str, text: str
) -> None:
    assert sender == ctx["contact"]
    _deliver_and_process(intake, run, ctx, text, sender)


@when(parsers.parse('an email contains "{text}"'))
def _email_contains(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], text: str
) -> None:
    _deliver_and_process(intake, run, ctx, text)


@when(parsers.parse('a buyer asks to change the port of discharge to a port in "{destination}"'))
def _buyer_asks_port_change(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], destination: str
) -> None:
    assert destination == ctx["destination"]
    text = f"Please change the port of discharge to a port in {destination}"
    ids, result = run(m55.send(intake, "bdd-07-s", text, intent="order_modification"))
    ctx.update(ids=ids, result=result, ticket_id=ids["ticket_id"])


# --- Then -------------------------------------------------------------------------------------
@then(parsers.parse('the intent is "{intent}"'))
def _intent_is(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], intent: str
) -> None:
    ticket = run(intake.ticket(ctx["ticket_id"]))
    assert ticket.primary_intent == intent
    message = run(intake.message(ctx["ids"]["message_id"]))
    assert message.classification["primary"]["intent"] == intent


@then(parsers.re(r'the ticket status is "(?P<status>[a-z_]+)" to "(?P<to>[a-z_]+)"$'))
def _status_to(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], status: str, to: str
) -> None:
    ticket = run(intake.ticket(ctx["ticket_id"]))
    assert (ticket.status, ticket.escalated_to) == (status, to)


@then("no outbound email is sent")
def _no_outbound(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    assert m55.sent(intake) == []
    assert run(intake.messages_of(ctx["ticket_id"], "outbound")) == []


@then("no tool other than read tools is called")
def _only_read_tools(intake: IntakeEnv, ctx: dict[str, Any]) -> None:
    assert intake.mcp.write_calls == []
    assert {c.name for c in intake.mcp.calls}.isdisjoint(WRITE_TOOLS)
    assert intake.mcp.calls == []  # an R4 subtask runs no SOP: not even a read


@then(parsers.parse('the ticket is escalated to "{to}" and assigned a supervisor watcher'))
def _escalated_with_watcher(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], to: str
) -> None:
    ticket = run(intake.ticket(ctx["ticket_id"]))
    assert (ticket.status, ticket.escalated_to) == ("escalated", to)
    (watcher,) = run(m55.watchers(intake, ctx["ticket_id"]))
    assert watcher["watcher"] == "role:supervisor"


@then(parsers.parse('the ticket is escalated to "{to}" with flag "{flag}"'))
def _escalated_with_flag(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], to: str, flag: str
) -> None:
    ticket = run(intake.ticket(ctx["ticket_id"]))
    assert (ticket.status, ticket.escalated_to) == ("escalated", to)
    assert flag in ticket.flags
    assert ticket.status_reason == flag == "sanctions_hit"


@then(parsers.parse('"{tool}" is not called'))
def _tool_not_called(intake: IntakeEnv, ctx: dict[str, Any], tool: str) -> None:
    assert tool in WRITE_TOOLS
    assert intake.mcp.count(tool) == 0
    assert intake.mcp.calls == []  # the screen ends the run before any SOP
    assert ctx["result"].path.index("escalate") > 0  # it really ran to the escalation
