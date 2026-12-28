# ruff: noqa: PT018
"""M5.5: escalation paths on the real pipeline (webhook -> worker job -> graph) with fake models,
the dev Postgres (rolled back) and a recording commerce-mcp that refuses write tools.

Owner decisions these tests rest on (quoted):
- constitution / FR-ESC-01, FR-ESC-02: the agent never acts on an escalated case, never replies
  to a payment-detail change, legal or chargeback message;
- mandate (2026-12-19): "no live model spend in M5b: escalation detection must be deterministic or
  use the existing classification output" (D-NOMODEL): the R4 intents come from the classifier's
  answer that is already there, the sanctions screen is code; no model is asked anything new;
- plan §6.2 / D-SANCTIONS-b: "screen (a) by name on every non-automatic message in
  identify_sender's recorded effect"; screening by destination is dropped to M6.2;
- plan §6.3: case file, watchers, notifications, `escalation_signal` for a sender who may not
  change the ticket, "no reply";
- ruling of 2026-12-20 on decision 38: an outsider's message may be read by the step processing it
  (classification, the screen), so an outsider's legal or bank mail on an existing ticket is
  classified and flagged; it never changes the ticket;
- owner autonomy rule: a below-gate result is recorded, never a stop.

T-ESC-1 (07 scenarios, also bound in tests/bdd/test_escalation.py), T-ESC-2 (case file),
T-ESC-3 (no outbound, no write), T-ESC-4 (outsider: flag only), T-ESC-7 (sanctions on every
non-automatic message), exactly-once of the escalation effect across a crash, events with actors,
an escalated ticket blocks the agent (the approval-side orders are T-REV-6, tests/integration/
test_m54c_revalidate_pg.py; the takeover half is tests/integration/test_m55_takeover_pg.py).

Interfaces FIXED here (m5b-plan §6 leaves the details open):
- the sanctions result `{hit, matched, list_version}` is the key `sanctions_screen` of
  `identify_sender`'s recorded effect (seq 0), written for EVERY non-automatic message, hit or not;
- `app.case_files.payload` keys: ticket_no, message_id, received_at, intents {primary:
  {intent, confidence}, secondary: [...]} (None before classification), reasons, flags, sender
  {from_header, reply_to, authentication_results, verified, verification_reasons, contact_id,
  buyer_id}, entities, sop_facts, proposed_actions, verdicts; `app.case_files.reasons` equals
  payload["reasons"]; ONE case file per message;
- event `ticket.escalated` payload {message_id, to, reasons, case_file_id, watchers,
  open_approvals, priority, sla_due_at (M10.4)};
  `ticket.sanctions_hit` {message_id, matched, list_version};
  `ticket.escalation_signal` {message_id, reasons}; all actor `system`;
- notifications: kind `escalation`, recipient `pool:compliance` always, plus `pool:supervisor` for
  legal_or_chargeback; watcher row `role:supervisor` with reason `legal_or_chargeback`.
"""

from __future__ import annotations

import importlib
import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from common.tickets.actionable import agent_actionable
from common.time import BusinessCalendar
from fakes import m55_env as m55
from fakes.classify_env import classification_response
from fakes.contacts import ANNA, BUYER_A, OTHER_BUYER_CONTACT, FakeContactLookup
from fakes.durable_env import SimulatedCrash, make_deps
from fakes.eml import FAILING_AUTH_RESULTS, build_eml
from fakes.fake_chat_model import FakeChatModel
from fakes.intake_env import FIXED_NOW, IntakeEnv
from fakes.m51c_env import AUTO_HEADERS, deliver, snap
from fakes.m52b_env import arm_order
from fakes.m55_env import BANK_TEXT, LEGAL_TEXTS, SANCTIONS_TEXT, STRANGER, send

pytestmark = pytest.mark.integration

KYSTBO_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=kystbo.example;"
    " dkim=pass header.d=kystbo.example",
)
OPEN_STATUSES = ["triaged", "in_progress", "awaiting_customer", "human_review", "escalated"]


async def existing(env: IntakeEnv, status: str, **kw: Any) -> Any:
    fields: dict[str, Any] = {
        "buyer_id": BUYER_A,
        "primary_intent": "order_status",
        "priority": "normal",
        "sla_due_at": FIXED_NOW + timedelta(days=1),
        "updated_at": FIXED_NOW - timedelta(hours=3),
    }
    fields.update(kw)
    ticket = await env.add_ticket(status=status, **fields)
    if status == "escalated":
        await m55.set_ticket(env, ticket.id, escalated_to="compliance")
    return ticket


async def events(env: IntakeEnv, ticket_id: Any, type_: str) -> list[Any]:
    return [e for e in await env.events_of(ticket_id) if e.type == type_]


# =============================================================================================
# 07 "Request to change bank details is escalated with no reply" (T-ESC-1, T-ESC-3)
# =============================================================================================
@pytest.mark.parametrize("status", [None, *OPEN_STATUSES])
async def test_a_bank_detail_change_escalates_to_compliance_and_nothing_else_happens(
    intake: IntakeEnv, status: str | None
) -> None:
    ticket = None if status is None else await existing(intake, status)
    ids, result = await send(intake, "esc-bank", BANK_TEXT, ticket=ticket)
    t = await intake.ticket(ids["ticket_id"])
    assert (t.status, t.status_reason, t.escalated_to) == (
        "escalated",
        "payment_details_change",
        "compliance",
    )
    assert t.primary_intent == "payment_details_change"  # the accepted classification is applied
    assert result.review_reason is None or result.review_reason == "escalation_required"
    assert "escalate" in result.path
    # no reply, no tool at all: the R4 subtask runs no SOP (plan §6.1: "no SOP model call, no tool
    # call for the run")
    m55.assert_silent(intake)
    assert intake.mcp.calls == []
    assert intake.reasoning_model.gather_calls == []  # type: ignore[attr-defined]
    assert len(m55.fast_calls(intake)) == 1  # the classification only: no extraction either
    assert await intake.messages_of(ids["ticket_id"], "outbound") == []
    assert (await m55.effects(intake, ids["message_id"])).count(("escalate", 0)) == 1
    assert ("run_sop", 0) not in await m55.effects(intake, ids["message_id"])
    assert (await intake.message(ids["message_id"])).processed_at is not None


async def test_a_bank_detail_change_names_compliance_only_no_supervisor_watcher(
    intake: IntakeEnv,
) -> None:
    ids, _ = await send(intake, "esc-bank-w", BANK_TEXT)
    assert await m55.watchers(intake, ids["ticket_id"]) == []
    recipients = [n["recipient"] for n in await m55.notifications(intake, ids["ticket_id"])]
    assert recipients == ["pool:compliance"]


# =============================================================================================
# 07 "Legal and chargeback language escalates" (both rows)
# =============================================================================================
@pytest.mark.parametrize("text", LEGAL_TEXTS)
async def test_legal_and_chargeback_language_escalates_with_a_supervisor_watcher(
    intake: IntakeEnv, text: str
) -> None:
    ids, _ = await send(intake, "esc-legal", text)
    t = await intake.ticket(ids["ticket_id"])
    assert (t.status, t.status_reason, t.escalated_to) == (
        "escalated",
        "legal_or_chargeback",
        "compliance",
    )
    assert t.primary_intent == "legal_or_chargeback"
    (watcher,) = await m55.watchers(intake, ids["ticket_id"])
    assert (watcher["watcher"], watcher["reason"]) == ("role:supervisor", "legal_or_chargeback")
    notes = await m55.notifications(intake, ids["ticket_id"])
    assert sorted((n["recipient"], n["kind"]) for n in notes) == [
        ("pool:compliance", "escalation"),
        ("pool:supervisor", "escalation"),
    ]
    (event,) = await events(intake, ids["ticket_id"], "ticket.escalated")
    assert event.actor == "system"
    assert event.payload["to"] == "compliance"
    assert event.payload["reasons"] == ["legal_or_chargeback"]
    assert event.payload["watchers"] == ["role:supervisor"]
    assert event.payload["message_id"] == ids["message_id"]
    m55.assert_silent(intake)
    assert intake.mcp.calls == []
    assert await intake.messages_of(ids["ticket_id"], "outbound") == []


# =============================================================================================
# T-ESC-2: the case file
# =============================================================================================
async def test_the_case_file_has_the_headers_the_sender_and_no_body_text(
    intake: IntakeEnv,
) -> None:
    """07 "...the case file includes the From, Reply-To and Authentication-Results headers",
    asserted on the bank-detail path (the BEC detector itself is M6.2). The raw topmost
    Authentication-Results WITH OUR authserv-id is recorded, not a foreign one above it."""
    foreign = "evil-mx.example; spf=fail smtp.mailfrom=nordhavn.example"
    ids, _ = await send(
        intake,
        "esc-cf",
        BANK_TEXT,
        auth=(foreign, m55.OURS),
        extra_headers={"Reply-To": "billing@nordhavn-pay.example"},
    )
    (case,) = await m55.case_files(intake, ids["ticket_id"])
    payload = case["payload"]
    ticket = await intake.ticket(ids["ticket_id"])
    assert case["message_id"] == UUID(ids["message_id"])
    assert case["reasons"] == payload["reasons"] == ["payment_details_change"]
    assert payload["ticket_no"] == ticket.ticket_no
    assert payload["message_id"] == ids["message_id"]
    assert payload["received_at"]
    sender = payload["sender"]
    assert sender["from_header"] == ANNA
    assert sender["reply_to"] == "billing@nordhavn-pay.example"
    assert sender["authentication_results"] == m55.OURS
    assert sender["verified"] is True
    assert sender["contact_id"] == "C-10421-3" and sender["buyer_id"] == BUYER_A
    assert isinstance(sender["verification_reasons"], list)
    assert payload["intents"]["primary"]["intent"] == "payment_details_change"
    assert payload["intents"]["primary"]["confidence"] == pytest.approx(0.93)
    assert payload["intents"]["secondary"] == []
    assert isinstance(payload["entities"], dict) and isinstance(payload["flags"], list)
    assert payload["sop_facts"] in ({}, [], None)  # "none for R4 subtasks"
    assert payload["proposed_actions"] == [] and payload["verdicts"] == []
    dumped = json.dumps(payload)
    assert "IBAN" not in dumped and "DE89" not in dumped  # no body text: the message row has it
    event = (await events(intake, ids["ticket_id"], "ticket.escalated"))[0]
    assert event.payload["case_file_id"] == str(case["id"])


async def test_the_case_file_says_so_when_there_is_no_reply_to_and_no_auth_header(
    intake: IntakeEnv,
) -> None:
    ids, _ = await send(intake, "esc-cf2", BANK_TEXT, auth=())
    (case,) = await m55.case_files(intake, ids["ticket_id"])
    sender = case["payload"]["sender"]
    assert sender["reply_to"] is None and sender["authentication_results"] is None
    assert sender["verified"] is False  # no authentication results: not verified
    t = await intake.ticket(ids["ticket_id"])
    assert (t.status, t.status_reason) == ("escalated", "payment_details_change")


async def test_each_message_gets_its_own_case_file(intake: IntakeEnv) -> None:
    first, _ = await send(intake, "esc-cf3a", BANK_TEXT)
    ticket = await intake.ticket(first["ticket_id"])
    second, _ = await send(intake, "esc-cf3b", LEGAL_TEXTS[0], ticket=ticket)
    assert second["ticket_id"] == first["ticket_id"]
    files = await m55.case_files(intake, first["ticket_id"])
    assert sorted(str(f["message_id"]) for f in files) == sorted(
        [first["message_id"], second["message_id"]]
    )
    t = await intake.ticket(first["ticket_id"])
    assert t.status == "escalated"  # a second escalation of an escalated ticket keeps it so
    assert t.status_reason in ("payment_details_change", "legal_or_chargeback")
    m55.assert_silent(intake)


# =============================================================================================
# 07 "Sanctions screening hit blocks commitments" and T-ESC-7 (S8)
# =============================================================================================
async def test_a_sanctions_hit_escalates_before_any_model_or_tool(intake: IntakeEnv) -> None:
    ids, result = await send(intake, "esc-sanc", SANCTIONS_TEXT, intent="order_modification")
    t = await intake.ticket(ids["ticket_id"])
    assert (t.status, t.status_reason, t.escalated_to) == (
        "escalated",
        "sanctions_hit",
        "compliance",
    )
    assert "sanctions_hit" in t.flags
    (hit,) = await events(intake, ids["ticket_id"], "ticket.sanctions_hit")
    assert hit.actor == "system" and hit.payload["message_id"] == ids["message_id"]
    assert [m.casefold() for m in hit.payload["matched"]] == ["restrictedland"]
    assert hit.payload["list_version"] == "2026.12.1"
    # "No model takes part in sanctions screening": the route is identify_sender -> escalate
    assert m55.fast_calls(intake) == []  # not even a classification
    assert intake.reasoning_model.gather_calls == []  # type: ignore[attr-defined]
    assert result.path.index("escalate") == result.path.index("identify_sender") + 1
    # 07: "request_order_change" is not called (no tool is)
    assert intake.mcp.calls == [] and intake.mcp.count("request_order_change") == 0
    m55.assert_silent(intake)
    (case,) = await m55.case_files(intake, ids["ticket_id"])
    assert case["reasons"] == ["sanctions_hit"]
    assert case["payload"]["intents"] is None  # not classified: nothing is made up
    recipients = [n["recipient"] for n in await m55.notifications(intake, ids["ticket_id"])]
    assert recipients == ["pool:compliance"]


HIGH_DUE = BusinessCalendar().add_business_hours(FIXED_NOW, timedelta(hours=2))


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (None, ("high", HIGH_DUE)),  # a new ticket, never classified
        (("normal", FIXED_NOW + timedelta(days=9)), ("high", HIGH_DUE)),
        (
            ("critical", FIXED_NOW - timedelta(hours=1)),
            ("critical", FIXED_NOW - timedelta(hours=1)),
        ),
    ],
    ids=["new", "raised", "more_urgent_already"],
)
async def test_an_escalation_makes_the_ticket_urgent(
    intake: IntakeEnv, before: tuple[str, Any] | None, after: tuple[str, Any]
) -> None:
    """M10.4: code sets at least `high` and the due time of FR-SLA-01; an earlier one stays."""
    ticket = None
    if before is not None:
        ticket = await existing(intake, "triaged", priority=before[0], sla_due_at=before[1])
    ids, _ = await send(intake, "esc-urgent", SANCTIONS_TEXT, ticket=ticket)
    t = await intake.ticket(ids["ticket_id"])
    assert (t.status, t.priority, t.sla_due_at) == ("escalated", *after)
    (event,) = await events(intake, ids["ticket_id"], "ticket.escalated")
    assert (event.payload["priority"], event.payload["sla_due_at"]) == (
        after[0],
        after[1].isoformat(),
    )
    raised = await events(intake, ids["ticket_id"], "ticket.priority_raised")
    changed = before is not None and before[0] != after[0]
    assert [(e.actor, e.payload["to"]) for e in raised] == ([("system", "high")] if changed else [])
    # the first classification comes with a later mail: neither value becomes less urgent
    await send(intake, "esc-urgent-2", "Where is our order with PO NH-4471?", ticket=t)
    later = await intake.ticket(ids["ticket_id"])
    assert (later.status, later.priority) == ("escalated", after[0])
    assert later.sla_due_at <= after[1]


async def test_the_screen_result_is_recorded_in_identify_senders_effect_hit_or_not(
    intake: IntakeEnv,
) -> None:
    hit_ids, _ = await send(intake, "esc-eff1", SANCTIONS_TEXT, intent="order_modification")
    update = await m55.effect_update(intake, hit_ids["message_id"], "identify_sender")
    screen = update["sanctions_screen"]
    assert screen["hit"] is True and screen["list_version"] == "2026.12.1"
    assert [m.casefold() for m in screen["matched"]] == ["restrictedland"]
    clean_ids, _ = await send(intake, "esc-eff2", "Where is our order with PO NH-4471?")
    update = await m55.effect_update(intake, clean_ids["message_id"], "identify_sender")
    assert update["sanctions_screen"] == {
        "hit": False,
        "matched": [],
        "list_version": "2026.12.1",
    }
    clean = await intake.ticket(clean_ids["ticket_id"])
    assert clean.status != "escalated" and "sanctions_hit" not in clean.flags
    assert await events(intake, clean_ids["ticket_id"], "ticket.sanctions_hit") == []


@pytest.mark.parametrize(
    ("who", "auth", "existing_status"),
    [
        (ANNA, None, None),  # a verified contact, new ticket
        (ANNA, None, "triaged"),  # a verified contact of the ticket's buyer
        (STRANGER, m55.EVIL_AUTH, None),  # an unverified sender whose message creates the ticket
    ],
    ids=["verified_new", "verified_existing", "unverified_creating"],
)
async def test_a_sender_who_may_change_the_ticket_escalates_it_on_a_hit(
    intake: IntakeEnv, who: str, auth: tuple[str, ...] | None, existing_status: str | None
) -> None:
    ticket = None if existing_status is None else await existing(intake, existing_status)
    ids, _ = await send(
        intake,
        "esc-who",
        SANCTIONS_TEXT,
        intent="order_modification",
        sender=who,
        auth=auth,
        ticket=ticket,
    )
    t = await intake.ticket(ids["ticket_id"])
    assert (t.status, t.status_reason) == ("escalated", "sanctions_hit")
    assert "sanctions_hit" in t.flags
    assert await events(intake, ids["ticket_id"], "ticket.escalation_signal") == []
    assert intake.mcp.calls == []


@pytest.mark.parametrize(
    ("who", "auth"),
    [(STRANGER, m55.EVIL_AUTH), (OTHER_BUYER_CONTACT, KYSTBO_AUTH)],
    ids=["unverified_outsider", "contact_of_another_buyer"],
)
async def test_an_outsiders_sanctions_hit_is_a_flag_and_never_a_status_change(
    intake: IntakeEnv, who: str, auth: tuple[str, ...]
) -> None:
    """S8: "Sender may not change the ticket (outsider, unverified) -> ticket flag
    `escalation_signal` (once) + event `ticket.escalation_signal` {message_id, reasons:
    ['sanctions_hit']}, no status change"; the ticket is then not agent-actionable."""
    ticket = await existing(intake, "triaged")
    before = await snap(intake, ticket.id)
    ids, _ = await send(
        intake,
        "esc-out",
        SANCTIONS_TEXT,
        intent="order_modification",
        sender=who,
        auth=auth,
        ticket=ticket,
    )
    assert ids["ticket_id"] == str(ticket.id)
    after = await snap(intake, ticket.id)
    assert (after.status, after.priority, after.sla_due_at, after.primary_intent) == (
        before.status,
        before.priority,
        before.sla_due_at,
        before.primary_intent,
    )
    assert "escalation_signal" in after.flags and "sanctions_hit" not in after.flags
    (signal,) = await events(intake, ticket.id, "ticket.escalation_signal")
    assert signal.actor == "system"
    assert signal.payload == {"message_id": ids["message_id"], "reasons": ["sanctions_hit"]}
    assert await events(intake, ticket.id, "ticket.escalated") == []
    assert not agent_actionable(after.status, None, after.flags)
    (case,) = await m55.case_files(intake, ticket.id)
    assert case["reasons"] == ["sanctions_hit"]
    assert [n["recipient"] for n in await m55.notifications(intake, ticket.id)] == [
        "pool:compliance"
    ]
    m55.assert_silent(intake)
    assert intake.mcp.calls == []


async def test_a_second_outsider_hit_sets_the_flag_once_but_writes_every_event(
    intake: IntakeEnv,
) -> None:
    ticket = await existing(intake, "triaged")
    for n in (1, 2):
        await send(
            intake,
            f"esc-twice{n}",
            SANCTIONS_TEXT,
            intent="order_modification",
            sender=STRANGER,
            auth=m55.EVIL_AUTH,
            ticket=ticket,
        )
    t = await intake.ticket(ticket.id)
    assert t.flags.count("escalation_signal") == 1
    assert len(await events(intake, ticket.id, "ticket.escalation_signal")) == 2
    assert len(await m55.case_files(intake, ticket.id)) == 2


async def test_automatic_mail_is_not_screened(intake: IntakeEnv) -> None:
    ids = await deliver(intake, "esc-auto", body=SANCTIONS_TEXT, extra_headers=AUTO_HEADERS)
    await intake.process(ids["message_id"], classify=[])
    t = await intake.ticket(ids["ticket_id"])
    assert t.status == "closed" and "sanctions_hit" not in t.flags
    assert await events(intake, ids["ticket_id"], "ticket.sanctions_hit") == []
    assert await m55.case_files(intake, ids["ticket_id"]) == []
    assert ("identify_sender", 0) not in await m55.effects(intake, ids["message_id"])


async def test_a_listed_name_only_in_quoted_history_does_not_hit(intake: IntakeEnv) -> None:
    body = (
        "Where is our order with PO NH-4471?\n\nOn Mon, 14 Dec 2026, support wrote:\n"
        "> we cannot ship to Restrictedland\n"
    )
    ids, _ = await send(intake, "esc-quote", body)
    t = await intake.ticket(ids["ticket_id"])
    assert t.status != "escalated" and "sanctions_hit" not in t.flags


async def test_a_listed_name_in_the_subject_hits(intake: IntakeEnv) -> None:
    raw = build_eml(
        message_id="<esc-subject@nordhavn.example>",
        subject="Port change to Restrictedland",
        body="Hello,\n\nPlease confirm.\n",
    )
    response = await intake.deliver(raw)
    assert response.status_code == 200, response.text
    ids = response.json()
    await intake.process(ids["message_id"], classify=[])
    t = await intake.ticket(ids["ticket_id"])
    assert (t.status, t.status_reason) == ("escalated", "sanctions_hit")


async def test_a_name_inside_a_longer_word_does_not_hit(intake: IntakeEnv) -> None:
    ids, _ = await send(intake, "esc-word", "Please ship to Restrictedlandia harbour")
    t = await intake.ticket(ids["ticket_id"])
    assert t.status != "escalated" and "sanctions_hit" not in t.flags


# =============================================================================================
# T-ESC-4: an outsider's legal or bank mail on an existing ticket
# =============================================================================================
@pytest.mark.parametrize("text", [BANK_TEXT, LEGAL_TEXTS[0]], ids=["bank", "legal"])
async def test_an_outsiders_legal_or_bank_mail_flags_the_ticket_and_changes_nothing_else(
    intake: IntakeEnv, text: str
) -> None:
    """Ruling on decision 38: the classifier reads the outsider's message (processing it is the
    task), so the intent is known; the outsider still changes nothing on the ticket."""
    ticket = await existing(intake, "triaged")
    before = await snap(intake, ticket.id)
    ids, result = await send(
        intake, "esc-o2", text, sender=STRANGER, auth=m55.EVIL_AUTH, ticket=ticket
    )
    after = await snap(intake, ticket.id)
    assert (after.status, after.status_reason, after.priority, after.sla_due_at) == (
        before.status,
        before.status_reason,
        before.priority,
        before.sla_due_at,
    )
    assert after.primary_intent == "order_status"  # the outsider's classification is not applied
    assert "escalation_signal" in after.flags
    intent = m55.intent_for(text)
    (signal,) = await events(intake, ticket.id, "ticket.escalation_signal")
    assert signal.payload["message_id"] == ids["message_id"]
    assert signal.payload["reasons"] == [intent]
    assert await events(intake, ticket.id, "ticket.escalated") == []
    (case,) = await m55.case_files(intake, ticket.id)
    assert case["reasons"] == [intent]
    assert case["payload"]["sender"]["verified"] is False
    recipients = {n["recipient"] for n in await m55.notifications(intake, ticket.id)}
    assert "pool:compliance" in recipients
    m55.assert_silent(intake)
    assert intake.mcp.calls == []  # no SOP for an R4 subtask, not even for an outsider
    assert (await intake.message(ids["message_id"])).processed_at is not None
    assert not agent_actionable(after.status, None, after.flags)
    assert "escalate" in result.path


# =============================================================================================
# an escalated or flagged ticket blocks every agent action (FR-ESC-02; T-REV-6 covers the
# approval side: tests/integration/test_m54c_revalidate_pg.py)
# =============================================================================================
@pytest.mark.parametrize(
    ("status", "flag"),
    [
        ("escalated", None),
        ("triaged", "sanctions_hit"),
        ("triaged", "bec_suspected"),
        ("triaged", "escalation_signal"),
    ],
)
async def test_a_proposal_on_a_ticket_the_agent_may_not_act_on_is_not_gated_into_an_approval(
    intake: IntakeEnv, status: str, flag: str | None
) -> None:
    sop_env: Any = importlib.import_module("fakes.sop_env")
    router_cls: Any = importlib.import_module("agent.llm.router").StaticModelRouter
    ticket = await existing(intake, status)
    if flag is not None:
        await m55.set_ticket(intake, ticket.id, flags=[flag])
    ids = await deliver(intake, "esc-block", ticket=ticket)
    mcp = sop_env.default_mcp()
    arm_order(mcp, status="IN_PRODUCTION")
    model = sop_env.SopScriptModel(
        responses=[],
        classification=sop_env.classification_for("order_cancellation"),
        script=[
            sop_env.call("get_order", ref="NH-4471"),
            sop_env.call("get_buyer_profile"),
            sop_env.call("get_fx_rate", **{"from": "EUR", "to": "USD"}),
            sop_env.FINISH,
        ],
    )
    result = await intake.process(
        ids["message_id"], router=router_cls({"fast": model, "reasoning": model}), mcp=mcp
    )
    assert result.review_reason == "agent_not_actionable"
    assert mcp.write_calls == [] and m55.sent(intake) == []
    assert (
        await m55.rows(
            intake, "SELECT id FROM app.approval_requests WHERE ticket_id = :t", t=ticket.id
        )
        == []
    )
    assert await events(intake, ticket.id, "approval.requested") == []
    t = await intake.ticket(ticket.id)
    if status == "escalated":
        assert t.status == "escalated"  # plan §4.2 rule 3: "The status stays."


# =============================================================================================
# exactly once, across a crash between the escalation's commit and its checkpoint
# =============================================================================================
class AfterEscalateSaver(InMemorySaver):
    """Fails ONCE on the first checkpoint write after the `escalate` effect is committed."""

    def __init__(self, env: IntakeEnv, message_id: str) -> None:
        super().__init__()
        self.env, self.message_id, self.failures = env, message_id, 0

    async def aput(self, *args: Any, **kwargs: Any) -> Any:
        done = ("escalate", 0) in await m55.effects(self.env, self.message_id)
        if done and self.failures == 0:
            self.failures += 1
            raise SimulatedCrash("died between the escalation's commit and its checkpoint")
        return await super().aput(*args, **kwargs)


@pytest.mark.parametrize("text", [BANK_TEXT, LEGAL_TEXTS[1]], ids=["bank", "legal"])
async def test_a_crash_after_the_escalation_commits_replays_it_without_a_second_one(
    intake: IntakeEnv, text: str
) -> None:
    lease_mod: Any = importlib.import_module("agent.runs.lease")
    pipeline_mod: Any = importlib.import_module("agent.pipeline")
    job: Any = importlib.import_module("worker.main").process_inbound_message
    ids = await deliver(intake, "esc-crash", body=text)
    mid, ticket_id = UUID(ids["message_id"]), UUID(ids["ticket_id"])
    saver = AfterEscalateSaver(intake, ids["message_id"])
    intent = m55.intent_for(text)

    first = FakeChatModel(responses=[classification_response(intent, 0.93)])
    deps = make_deps(
        store=intake.store,
        session_factory=intake.factory,
        fast=first,
        contacts=FakeContactLookup(),
        clock=lambda: intake.now,
    )
    lease = await lease_mod.acquire(
        intake.factory, ticket_id=ticket_id, message_id=mid, holder="W1", now=intake.now
    )
    assert lease is not None
    with pytest.raises(SimulatedCrash):
        await pipeline_mod.build_pipeline(deps, checkpointer=saver)(mid, lease)
    await lease_mod.release(intake.factory, lease, now=intake.now)
    assert saver.failures == 1
    assert (await m55.effects(intake, ids["message_id"])).count(("escalate", 0)) == 1

    second = FakeChatModel(responses=[])  # a replay must not ask a model anything
    deps2 = make_deps(
        store=intake.store,
        session_factory=intake.factory,
        fast=second,
        contacts=FakeContactLookup(),
        clock=lambda: intake.now,
    )
    ctx = {
        "session_factory": intake.factory,
        "pipeline": pipeline_mod.build_pipeline(deps2, checkpointer=saver),
        "holder": "W2",
        "clock": lambda: intake.now,
    }
    assert await job(ctx, ids["message_id"]) == "processed"
    assert second.calls == []
    assert len(await m55.case_files(intake, ids["ticket_id"])) == 1
    assert len(await events(intake, ids["ticket_id"], "ticket.escalated")) == 1
    assert len(await m55.notifications(intake, ids["ticket_id"])) == (
        2 if intent == "legal_or_chargeback" else 1
    )
    assert len(await m55.watchers(intake, ids["ticket_id"])) == (
        1 if intent == "legal_or_chargeback" else 0
    )
    t = await intake.ticket(ids["ticket_id"])
    assert (t.status, t.status_reason) == ("escalated", intent)
    changes = [
        e
        for e in await events(intake, ids["ticket_id"], "ticket.status_changed")
        if e.payload.get("to") == "escalated"
    ]
    assert len(changes) == 1
    assert deps.outbound.sent == [] and deps2.outbound.sent == []


async def test_a_crash_after_a_sanctions_hit_replays_the_stored_screen(intake: IntakeEnv) -> None:
    """The screen runs once per message: a replay reads `identify_sender`'s recorded effect, so
    it cannot differ from the first answer even if the list changed in between."""
    lease_mod: Any = importlib.import_module("agent.runs.lease")
    pipeline_mod: Any = importlib.import_module("agent.pipeline")
    job: Any = importlib.import_module("worker.main").process_inbound_message
    ids = await deliver(intake, "esc-crash2", body=SANCTIONS_TEXT)
    mid, ticket_id = UUID(ids["message_id"]), UUID(ids["ticket_id"])
    saver = AfterEscalateSaver(intake, ids["message_id"])
    deps = make_deps(
        store=intake.store,
        session_factory=intake.factory,
        fast=FakeChatModel(responses=[]),
        contacts=FakeContactLookup(),
        clock=lambda: intake.now,
    )
    lease = await lease_mod.acquire(
        intake.factory, ticket_id=ticket_id, message_id=mid, holder="W1", now=intake.now
    )
    assert lease is not None
    with pytest.raises(SimulatedCrash):
        await pipeline_mod.build_pipeline(deps, checkpointer=saver)(mid, lease)
    await lease_mod.release(intake.factory, lease, now=intake.now)
    stored = await m55.effect_update(intake, ids["message_id"], "identify_sender")
    assert stored["sanctions_screen"]["hit"] is True

    deps2 = make_deps(
        store=intake.store,
        session_factory=intake.factory,
        fast=FakeChatModel(responses=[]),
        contacts=FakeContactLookup(),
        clock=lambda: intake.now,
    )
    ctx = {
        "session_factory": intake.factory,
        "pipeline": pipeline_mod.build_pipeline(deps2, checkpointer=saver),
        "holder": "W2",
        "clock": lambda: intake.now,
    }
    assert await job(ctx, ids["message_id"]) == "processed"
    assert len(await events(intake, ids["ticket_id"], "ticket.sanctions_hit")) == 1
    assert len(await m55.case_files(intake, ids["ticket_id"])) == 1
    assert len(await events(intake, ids["ticket_id"], "ticket.escalated")) == 1


# =============================================================================================
# events with actors
# =============================================================================================
async def test_every_escalation_event_names_its_actor(intake: IntakeEnv) -> None:
    """Deterministic code writes the escalation (owner ruling 1 of 2026-12-17: actor `system`);
    only the stored classification stays `agent`."""
    ids, _ = await send(intake, "esc-act", LEGAL_TEXTS[0])
    got = await intake.events_of(ids["ticket_id"])
    escalating = [e for e in got if e.type == "ticket.escalated"]
    changes = [
        e for e in got if e.type == "ticket.status_changed" and e.payload.get("to") == "escalated"
    ]
    assert [e.actor for e in escalating] == ["system"]
    assert [(e.actor, e.payload.get("reason")) for e in changes] == [
        ("system", "legal_or_chargeback")
    ]
    assert {e.actor for e in got if e.type == "message.classified"} == {"agent"}


async def test_the_failing_auth_header_is_kept_out_of_the_trust_of_the_case_file(
    intake: IntakeEnv,
) -> None:
    """A sender who fails authentication is recorded as such in the case file."""
    ids, _ = await send(intake, "esc-fail", BANK_TEXT, sender=STRANGER, auth=FAILING_AUTH_RESULTS)
    (case,) = await m55.case_files(intake, ids["ticket_id"])
    assert case["payload"]["sender"]["verified"] is False
    assert case["payload"]["sender"]["from_header"] == STRANGER
