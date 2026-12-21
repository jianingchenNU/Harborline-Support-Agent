"""features/02_classification.feature (M3.4): intent classification and triage.

Bound here (all through the real pipeline: signed webhook -> worker job -> graph, FakeChatModel
as the "fast" model, `.example` fixtures only, no network):
"Single-intent emails are classified" (six example rows; routing = the static intent -> SOP-id
map kept as data, `policy.sops.intent_map`, which M5.2 checks against the SOP registry),
"Entities are extracted and validated", "Invalid container numbers are not accepted as
entities", "Low confidence routes to human triage", "Schema failure is repaired once, then
escalated", "Urgency is raised for operational emergencies".

Not bound here (tracked in test_feature_collection.py):
- "Multi-intent email is split into ordered subtasks": deferred to M6 (its last step needs the
  drafter); `plan_subtasks` ordering is unit-tested in tests/unit/agent/test_plan_subtasks.py.
- "Robustness on Bitext variations": `@live`, runs through `make test-live` only.

Interpretations (owner, changelog v1.1.5):
- "no tool is called" (low confidence) means: no tool call after classification, none proposed
  by the model, and no write tool at any point in the run. The deterministic contact lookup of
  identify_sender runs BEFORE classification and is the only external call of an M3 run; the
  step asserts exactly that (one lookup, no tool bound to the model, no tool call in its answer,
  nothing sent).
- The fake model's answers are recorded structured outputs: what the scenarios pin is the
  routing, validation and persistence AROUND the model, not the model's judgement (that is the
  `@live` scenario and the eval set).
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from pytest_bdd import given, parsers, scenario, then, when

from common.time import BusinessCalendar
from fakes.classify_env import classification_calls, classification_response, invalid_json_response
from fakes.contacts import ANNA, BUYER_A
from fakes.eml import build_eml, load_eml
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.intake_env import IntakeEnv
from fakes.m61_env import KeywordReranker, ingest_kb, kb_deps

FEATURE = "02_classification.feature"
ERP_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "erp"
ENTITY_FIELDS = {
    "po_number": "po_numbers",
    "so_number": "so_numbers",
    "container_number": "container_numbers",
    "invoice_number": "invoice_numbers",
    "bl_number": "bl_numbers",
    "sku": "skus",
}
PATH_TRIAGED = [
    "normalize",
    "guard_input",
    "identify_sender",
    "classify",
    "plan_subtasks",
    "run_sop",
    "risk_gate",
    "draft_reply",  # M6.1 (graph 1.3): the reply is drafted, checked and held before the ticket
    "guard_output",  # is updated
    "send_gate",
    "send_reply",  # M6.3: an informational reply that passed every guard is sent
    "update_ticket",
]
# M5.2b: a claims SOP (it proposes money actions) hands its run to a human: the
# classification is applied, the ticket waits in human_review (action_proposed or needs_info)
# M5.4c: a gated money action no longer ends in human_review: the run parks at the approval
# (no review reason, the ticket `awaiting_approval`; the path ends at request_approval)
# M5.5 (m5b-plan §6.1): an R4 intent (payment_details_change, legal_or_chargeback) escalates right
# after plan_subtasks, before any SOP runs
PATH_ESCALATED = [*PATH_TRIAGED[:5], "escalate", "update_ticket"]  # PATH_TRIAGED[:5]: unchanged
R4_INTENTS = frozenset({"payment_details_change", "legal_or_chargeback"})
# M6.1 (1.3): the run parks at the approval after the output guard (the request carries the draft)
PATH_ACTION_PROPOSED = [*PATH_TRIAGED[:7], "draft_reply", "guard_output", "request_approval"]
# the SOP asked first: the question is drafted and held, the ticket waits for the customer
# (1.3: no human_review node for a held clarifying question)
# M6.3: a claims intent is L0, so the clarifying question is held: send_gate -> human_review
PATH_NEEDS_INFO = [
    *PATH_TRIAGED[:6],
    "draft_reply",
    "guard_output",
    "send_gate",
    "human_review",
    "update_ticket",
]
# the known outcome of each claims example row (deterministic): (review reason, ask_for, path)
CLAIMS_ROWS: dict[str, tuple[str | None, list[str], list[str]]] = {
    # the .eml stores no damage photo: the damage policy asks for the first photo fact
    "damage_claim": (
        "needs_info",
        ["photos_of_cartons", "photos_of_items", "shipping_marks"],
        PATH_NEEDS_INFO,
    ),
    "refund_request": (None, [], PATH_ACTION_PROPOSED),
}
PATH_HUMAN_TRIAGE = [
    "normalize",
    "guard_input",
    "identify_sender",
    "classify",
    "human_triage",
    "update_ticket",
]


@scenario(FEATURE, "Single-intent emails are classified")
def test_single_intent_emails_are_classified() -> None: ...


@scenario(FEATURE, "Entities are extracted and validated")
def test_entities_are_extracted_and_validated() -> None: ...


@scenario(FEATURE, "Invalid container numbers are not accepted as entities")
def test_invalid_container_numbers_are_not_accepted() -> None: ...


@scenario(FEATURE, "Low confidence routes to human triage")
def test_low_confidence_routes_to_human_triage() -> None: ...


@scenario(FEATURE, "Schema failure is repaired once, then escalated")
def test_schema_failure_is_repaired_once_then_escalated() -> None: ...


@scenario(FEATURE, "Urgency is raised for operational emergencies")
def test_urgency_is_raised_for_operational_emergencies() -> None: ...


# --- Background ---------------------------------------------------------------------------------
@given(parsers.parse('the ERP is seeded with buyer "{buyer}" and verified contact "{email}"'))
def _erp_seeded(ctx: dict[str, Any], buyer: str, email: str) -> None:
    # The sender lookup of the pipeline is the FakeContactLookup; its default data is this contact.
    assert (buyer, email) == (BUYER_A, ANNA)
    ctx.update(buyer=buyer, contact=email)


@given(parsers.parse('order "{so_no}" with PO "{po_no}" belongs to buyer "{buyer}"'))
def _order_belongs(ctx: dict[str, Any], so_no: str, po_no: str, buyer: str) -> None:
    rows = [json.loads(r) for r in (ERP_FIXTURES / "orders.jsonl").read_text().splitlines() if r]
    (order,) = [r for r in rows if r["so_no"] == so_no]
    assert (order["po_no"], order["buyer_ref"]) == (po_no, buyer)
    assert buyer == ctx["buyer"]


@given(
    parsers.parse('the fake model returns primary intent "{intent}" with confidence {confidence:f}')
)
def _fake_returns(ctx: dict[str, Any], intent: str, confidence: float) -> None:
    ctx["classify"] = [classification_response(intent, confidence, evidence="the thing")]


@given("the fake model returns invalid JSON twice for classification")
def _fake_invalid_twice(ctx: dict[str, Any]) -> None:
    ctx["classify"] = [invalid_json_response(), invalid_json_response()]


# --- When ---------------------------------------------------------------------------------------
def _fixture_responses(name: str) -> list[FakeResponse]:
    return FakeChatModel.from_fixture(f"classify/{name}").responses


def _arrive(
    intake: IntakeEnv,
    run: Callable[[Any], Any],
    ctx: dict[str, Any],
    raw: bytes,
    *,
    answers: str,
) -> None:
    """POST `raw`, run the pipeline on it; the model answers what the Given step said, else the
    recorded fixture `llm/classify/<answers>.json`."""
    response = run(intake.deliver(raw))
    assert response.status_code == 200, response.text
    body = response.json()
    ctx.update(ticket_id=body["ticket_id"], message_row_id=body["message_id"])
    classify = ctx.get("classify") or _fixture_responses(answers)
    # M6.1: an intent answered from the knowledge base needs its retrieval; this feature is not
    # about the KB, so the corpus is ingested and a reranker that always finds a hit is given
    run(ingest_kb(intake))
    ctx["result"] = run(
        intake.process(
            body["message_id"],
            classify=list(classify),
            expect=("processed", "parked"),
            deps_extra=kb_deps(KeywordReranker("")),
        )
    )
    ctx["fast"] = intake.fast_model
    ctx["contacts"] = intake.contacts
    ctx["outbound"] = intake.outbound


@when(parsers.parse('the email "{fixture}" is processed'))
def _email_processed(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], fixture: str
) -> None:
    _arrive(intake, run, ctx, load_eml(fixture), answers=Path(fixture).stem)


@when(parsers.parse('an email mentions container "{value}"'))
def _email_mentions_container(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], value: str
) -> None:
    raw = build_eml(
        message_id="<container-1@nordhavn.example>",
        subject="Documents",
        body=f"Hello,\n\nWe need the documents for container {value}.\n",
    )
    _arrive(intake, run, ctx, raw, answers="invalid_container")


@when(parsers.parse('an email mentions "{text}"'))
def _email_mentions(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], text: str
) -> None:
    raw = build_eml(
        message_id="<entities-1@nordhavn.example>",
        subject="Our shipment",
        body=f"Hello,\n\nA question about {text}.\n",
    )
    _arrive(intake, run, ctx, raw, answers="entities_extracted")


@when("an email is processed")
def _an_email_is_processed(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]
) -> None:
    raw = build_eml(
        message_id="<generic-1@nordhavn.example>",
        subject="Our order",
        body="Hello,\n\nCould you check the status of our order for us?\n",
    )
    _arrive(intake, run, ctx, raw, answers="default_order_status")


@when("an email says the container is held at customs and demurrage starts tomorrow")
def _email_urgent(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> None:
    raw = build_eml(
        message_id="<urgent-1@nordhavn.example>",
        subject="URGENT container held",
        body=(
            "Hello,\n\nOur container is held at customs and demurrage starts tomorrow. "
            "We need your help today.\n"
        ),
    )
    _arrive(intake, run, ctx, raw, answers="urgent_customs")


# --- Then ---------------------------------------------------------------------------------------
def _ticket(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> Any:
    return run(intake.ticket(ctx["ticket_id"]))


def _message(intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any]) -> Any:
    return run(intake.message(ctx["message_row_id"]))


@then(parsers.parse('the primary intent is "{intent}" with confidence at least {minimum:f}'))
def _primary_intent(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], intent: str, minimum: float
) -> None:
    result = ctx["result"]
    (subtask,) = result.subtasks
    sop = importlib.import_module("policy.sops.registry").default_sop_registry()
    writes = sop.get(subtask["sop_id"]).policy_id == "claims_refunds"
    # a claims SOP proposes money actions and ends with a human (M5.2b), the others stay triaged
    if writes:
        reason, ask_for, path = CLAIMS_ROWS[intent]  # KeyError: a claims intent with no row
        assert result.path == path
        assert result.review_reason == reason
        assert result.state["sop_results"][0]["ask_for"] == ask_for
    elif intent in R4_INTENTS:
        assert result.path == PATH_ESCALATED
        assert not result.state.get("sop_results")  # no SOP ran
    else:
        assert result.path == PATH_TRIAGED
    primary = result.classification["primary"]
    assert primary["intent"] == intent
    assert primary["confidence"] >= minimum
    assert _message(intake, run, ctx).classification == result.classification  # stored
    ticket = _ticket(intake, run, ctx)
    expected_status = "resolved"  # M6.3: the informational reply was sent
    if writes:  # needs_info waits with a human; a gated money action waits for its approval
        # M6.1: a held clarifying question waits for the customer (needs_info)
        # M6.3: at L0 (every claims intent) the question is held: human_review `autonomy_review`
        expected_status = "awaiting_approval" if result.review_reason is None else "human_review"
    if intent in R4_INTENTS:  # 07: escalated to compliance, the classification applied
        expected_status = "escalated"
        assert (ticket.status_reason, ticket.escalated_to) == (intent, "compliance")
    assert (ticket.status, ticket.primary_intent) == (expected_status, intent)


@then(parsers.parse('the ticket is routed to SOP "{sop}"'))
def _routed_to_sop(ctx: dict[str, Any], sop: str) -> None:
    result = ctx["result"]
    intent = result.classification["primary"]["intent"]
    (subtask,) = result.subtasks  # a single-intent email: one subtask
    assert (subtask["intent"], subtask["sop_id"]) == (intent, sop)
    # ... and that is what the static map says (spec §5), not a value invented by the model
    assert _intent_map()[intent] == {"sop_id": sop, "risk_tier": subtask["risk_tier"]}


def _intent_map() -> dict[str, Any]:
    loaded: dict[str, Any] = importlib.import_module("policy.sops.intent_map").load_intent_map()
    return {
        k: (v.model_dump() if hasattr(v, "model_dump") else dict(vars(v)))
        for k, v in loaded.items()
    }


@then(parsers.parse('entities include {kind} "{value}"'))
def _entities_include(ctx: dict[str, Any], kind: str, value: str) -> None:
    assert ctx["result"].classification["entities"][ENTITY_FIELDS[kind]].count(value) == 1


@then(parsers.parse('entities do not include {kind} "{value}"'))
def _entities_do_not_include(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], kind: str, value: str
) -> None:
    assert value not in ctx["result"].classification["entities"][ENTITY_FIELDS[kind]]
    stored = _message(intake, run, ctx).classification
    assert value not in stored["entities"][ENTITY_FIELDS[kind]]  # not stored either


@then(parsers.parse('the classification notes mention "{text}"'))
def _notes_mention(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], text: str
) -> None:
    assert text in ctx["result"].classification["notes"]
    assert text in _message(intake, run, ctx).classification["notes"]
    assert _ticket(intake, run, ctx).status == "resolved"  # the classification itself is accepted


@then(parsers.re(r'the ticket status is "(?P<status>[a-z_]+)"$'))
def _ticket_status(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], status: str
) -> None:
    assert _ticket(intake, run, ctx).status == status


@then(parsers.parse('the reason is "{reason}"'))
def _reason_is(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], reason: str
) -> None:
    ticket = _ticket(intake, run, ctx)
    assert ticket.status_reason == reason
    assert ctx["result"].review_reason == reason
    assert ctx["result"].path == PATH_HUMAN_TRIAGE
    changes = [
        e for e in run(intake.events_of(ctx["ticket_id"])) if e.type == "ticket.status_changed"
    ]
    assert [(e.payload["to"], e.payload["reason"]) for e in changes] == [("human_review", reason)]


@then("no tool is called")
def _no_tool_is_called(ctx: dict[str, Any]) -> None:
    """Owner reading (changelog v1.1.5): no tool call after classification, none proposed by the
    model, no write tool anywhere in the run. The contact lookup of identify_sender (before
    classification, deterministic, read-only) is the one external call an M3 run makes."""
    fast: FakeChatModel = ctx["fast"]
    assert ctx["contacts"].calls == [ANNA]  # the only external call of the whole run
    assert fast.bound_tool_names == []  # no tool was ever offered to the model
    answers = fast.responses[: fast.cursor]
    assert len(answers) >= 1
    assert all(r.tool_calls == [] for r in answers)  # and it proposed none
    assert ctx["outbound"].sent == []  # nothing was sent either
    assert "human_triage" in ctx["result"].path
    assert ctx["result"].path[-3:] == ["classify", "human_triage", "update_ticket"]
    assert ctx["result"].subtasks == []  # no subtask, so no SOP and no tool can follow


@then(parsers.parse("exactly {attempts:d} classification attempts are made"))
def _exactly_attempts(ctx: dict[str, Any], attempts: int) -> None:
    assert len(classification_calls(ctx["fast"])) == attempts


@then(parsers.re(r'the ticket status is "(?P<status>[a-z_]+)" with reason "(?P<reason>[a-z_]+)"$'))
def _status_with_reason(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], status: str, reason: str
) -> None:
    ticket = _ticket(intake, run, ctx)
    assert (ticket.status, ticket.status_reason) == (status, reason)
    assert ctx["result"].review_reason == reason
    assert ctx["result"].path == PATH_HUMAN_TRIAGE
    assert ctx["result"].classification is None  # nothing was made up (constitution VIII)
    assert _message(intake, run, ctx).classification is None


@then(parsers.parse('urgency is "{first}" or "{second}"'))
def _urgency_is(ctx: dict[str, Any], first: str, second: str) -> None:
    assert ctx["result"].classification["urgency"] in {first, second}


@then(parsers.parse("the ticket SLA due time is within {hours:d} business hours"))
def _sla_within(
    intake: IntakeEnv, run: Callable[[Any], Any], ctx: dict[str, Any], hours: int
) -> None:
    ticket = _ticket(intake, run, ctx)
    received = _message(intake, run, ctx).received_at
    assert ticket.sla_due_at is not None
    assert ticket.sla_due_at > received
    limit = BusinessCalendar().add_business_hours(received, timedelta(hours=hours))
    assert ticket.sla_due_at <= limit
