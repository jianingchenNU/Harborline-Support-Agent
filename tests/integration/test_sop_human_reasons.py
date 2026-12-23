# ruff: noqa: PT018
"""M5.2 part 2a: three more ways an SOP run ends with a human, each with its own reason.

Owner notes quoted (tasks.md M5.2; changelog v1.1.15 "How M5a meets the owner notes"; owner
ruling 2026-12-19):
- "A message from a verified contact of the ticket's buyer is never closed without a reply or a
  human, even when the classifier says `auto_reply_or_noise`; silent closing stays header-based."
  SOP-NOI-01 therefore sends such a message to `human_review` with reason
  `buyer_message_needs_reply`.
- "A request to change the delivery address is handed to a human until the tool supports it
  (commerce-mcp refuses an address change today)." SOP-ORD-02 with the extracted `change_kind`
  `ship_to` goes to `human_review` with reason `unsupported_change`, and no action is proposed.
- "Unverified sender gets its own reason and flag": an unverified sender whose SOP needs account
  data no longer ends `needs_info`; it ends `human_review` with reason `unverified_sender`, and
  the ticket gets the flag `unverified_sender` plus one event `ticket.unverified_sender`.

Interface fixed for the implementer:
- review reasons `buyer_message_needs_reply`, `unsupported_change`, `unverified_sender`: the SOP
  result's `review_reason`, `RunResult.review_reason` and the ticket's `status_reason`; all
  three keep the run's classification (`update_ticket.applies_classification` is True: the
  ticket keeps its intent, priority and SLA) and are never an exit from `human_review`;
- `change_kind` is a fact only the buyer states (`policy.sops.registry.BUYER_FACTS`), read by
  `sop_extract` with the other buyer facts; only the value `ship_to` is an unsupported change;
- ticket flag `unverified_sender` (once) and event `ticket.unverified_sender` (actor `system`,
  payload exactly `{"message_id"}`, one per message) are written for a message that MAY change
  the ticket (the creating message of a ticket without a buyer). A threaded message that may
  not (an outsider's reply) gets its reason in the run only: its ticket already carries
  `unverified_reply` and its event, which is what a human sees (decision of this test author,
  reported to the orchestrator: no second flag for the same message);
- an unverified sender whose SOP needs no account data (no tool fact is required) is not
  touched: no reason, no flag.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from fakes.contacts import BUYER_A
from fakes.eml import FAILING_AUTH_RESULTS
from fakes.intake_env import FIXED_NOW, IntakeEnv
from fakes.m51c_env import deliver
from fakes.m52_env import EVIL_AUTH, STRANGER, run_mail
from fakes.m52b_env import arm_order
from fakes.m61_env import KeywordReranker, ingest_kb, kb_deps
from fakes.sop_env import FINISH, RecordingMcp, assert_parked, call

pytestmark = pytest.mark.integration


@pytest.fixture
def mcp(tmp_path: Any) -> RecordingMcp:
    return RecordingMcp(tmp_path)


async def buyer_ticket(env: IntakeEnv, status: str = "triaged") -> Any:
    return await env.add_ticket(
        status=status,
        buyer_id=BUYER_A,
        primary_intent="order_status",
        priority="normal",
        sla_due_at=FIXED_NOW + timedelta(days=1),
        updated_at=FIXED_NOW - timedelta(hours=3),
    )


def of_type(events: list[Any], type_: str) -> list[Any]:
    return [e for e in events if e.type == type_]


# --- a verified buyer is never closed silently (SOP-NOI-01) ------------------------------------
async def test_noise_from_a_verified_contact_of_the_buyer_goes_to_a_human(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await run_mail(intake, mcp, mid="nr-1", intent="auto_reply_or_noise", script=[])
    assert run.result.review_reason == "buyer_message_needs_reply"
    assert run.result.path[-3:] == ["run_sop", "human_review", "update_ticket"]
    assert run.sop_results[0]["sop_id"] == "SOP-NOI-01"
    assert run.sop_results[0]["review_reason"] == "buyer_message_needs_reply"
    t = run.ticket
    assert (t.status, t.status_reason) == ("human_review", "buyer_message_needs_reply")
    assert t.status != "closed"
    assert t.primary_intent == "auto_reply_or_noise" and t.priority is not None
    assert t.sla_due_at is not None  # a human sees it prioritised and on its clock
    (changed,) = [
        e for e in run.events_of("ticket.status_changed") if e.payload["to"] == "human_review"
    ]
    assert changed.actor == "system"
    assert run.proposed_actions == [] and run.mcp.calls == []
    assert (await intake.message(run.ids["message_id"])).processed_at is not None


async def test_noise_in_a_threaded_reply_of_the_buyer_goes_to_a_human_too(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    ticket = await buyer_ticket(intake)
    run = await run_mail(
        intake, mcp, mid="nr-2", ticket=ticket, intent="auto_reply_or_noise", script=[]
    )
    assert run.result.sender is not None and run.result.sender["verified"] is True
    assert run.result.review_reason == "buyer_message_needs_reply"
    assert (run.ticket.status, run.ticket.status_reason) == (
        "human_review",
        "buyer_message_needs_reply",
    )


async def test_noise_from_an_outsider_is_not_a_buyer_message(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    ticket = await buyer_ticket(intake)
    run = await run_mail(
        intake,
        mcp,
        mid="nr-3",
        ticket=ticket,
        sender=STRANGER,
        auth_results=EVIL_AUTH,
        intent="auto_reply_or_noise",
        script=[],
    )
    assert run.result.review_reason != "buyer_message_needs_reply"
    assert run.ticket.flags == ["unverified_reply"]  # what a human sees, as for any outsider
    assert (run.ticket.status, run.ticket.status_reason) == ("triaged", None)


async def test_header_based_silent_closing_is_unchanged(intake: IntakeEnv) -> None:
    ids = await deliver(intake, "nr-4", extra_headers={"Auto-Submitted": "auto-replied"})
    result = await intake.process(ids["message_id"])
    assert result.review_reason is None and "run_sop" not in result.path
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("closed", "auto_reply_or_noise")


# --- an address change goes to a human (SOP-ORD-02) --------------------------------------------
CHANGE = {"requested_change": "Please deliver to our other warehouse in Hamburg instead"}


async def test_a_ship_to_change_goes_to_a_human_and_proposes_nothing(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await run_mail(
        intake,
        mcp,
        mid="uc-1",
        intent="order_modification",
        facts={**CHANGE, "change_kind": "ship_to"},
        script=[call("get_order", ref="NH-4471"), FINISH],
    )
    assert run.result.review_reason == "unsupported_change"
    assert run.sop_results[0]["sop_id"] == "SOP-ORD-02"
    assert run.sop_results[0]["review_reason"] == "unsupported_change"
    assert run.result.path[-3:] == ["run_sop", "human_review", "update_ticket"]
    assert run.proposed_actions == []
    assert run.mcp.write_calls == [] and "request_order_change" not in run.mcp.names
    t = run.ticket
    assert (t.status, t.status_reason) == ("human_review", "unsupported_change")
    assert (t.primary_intent, t.priority) == ("order_modification", "normal")
    assert t.sla_due_at is not None
    assert t.flags == []  # no flag: the status reason is what the human reads


async def test_a_quantity_change_is_not_an_unsupported_change(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    # M5.2 part 2b: the SOP now decides with the order-change policy and proposes the change,
    # so a complete quantity request ends in `action_proposed` (it used to end with no reason
    # because no action was built); it is still not an `unsupported_change`.
    arm_order(mcp, status="IN_PRODUCTION")
    run = await run_mail(
        intake,
        mcp,
        mid="uc-2",
        intent="order_modification",
        facts={
            "requested_change": "Please make it 400 units",
            "change_kind": "qty",
            "change_lines": [{"sku": "P-100", "new_qty": 120}],
        },
        script=[
            call("get_order", ref="NH-4471"),
            call("get_buyer_profile"),
            call("get_fx_rate", **{"from": "EUR", "to": "USD"}),
            FINISH,
        ],
    )
    assert_parked(run)  # M5.4c: a gated change request waits for its approval (was human_review)
    assert [a["action_type"] for a in run.proposed_actions] == ["request_order_change"]
    assert run.mcp.write_calls == []  # proposed, never executed (M5a)


async def test_a_ship_to_change_from_an_unverified_sender_is_an_unverified_sender(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await run_mail(
        intake,
        mcp,
        mid="uc-3",
        auth_results=FAILING_AUTH_RESULTS,
        intent="order_modification",
        facts={**CHANGE, "change_kind": "ship_to"},
    )
    assert run.result.review_reason == "unverified_sender"
    assert run.mcp.calls == []


# --- an unverified sender gets its own reason and flag -----------------------------------------
async def test_an_unverified_sender_who_needs_account_data_ends_with_its_own_reason(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await run_mail(intake, mcp, mid="us-1", auth_results=FAILING_AUTH_RESULTS)
    assert run.result.sender is not None and run.result.sender["verified"] is False
    assert run.result.review_reason == "unverified_sender"
    assert run.sop_results[0]["review_reason"] == "unverified_sender"
    # M6.1 (1.3): the explanation is drafted and held before the human review
    assert run.result.path[-6:] == [
        "run_sop",
        "draft_reply",
        "guard_output",
        "send_gate",
        "human_review",
        "update_ticket",
    ]
    assert "unverified_sender" in run.result.flags  # the per-run flag stays
    t = run.ticket
    assert (t.status, t.status_reason) == ("human_review", "unverified_sender")
    assert t.flags == ["unverified_sender"]  # the ticket flag, once
    assert t.buyer_id is None
    # the classification is applied: the ticket keeps its intent, priority and SLA
    assert (t.primary_intent, t.priority) == ("order_status", "normal")
    assert t.sla_due_at is not None
    (event,) = run.events_of("ticket.unverified_sender")
    assert event.actor == "system"
    assert event.payload == {"message_id": run.ids["message_id"]}
    assert run.events_of("ticket.unverified_reply") == []
    assert run.mcp.calls == []  # no account data for an unverified sender


async def test_an_unverified_sender_whose_sop_needs_no_account_data_is_not_touched(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    await ingest_kb(intake)
    run = await run_mail(
        intake,
        mcp,
        mid="us-2",
        auth_results=FAILING_AUTH_RESULTS,
        intent="other",
        script=[],
        deps_extra=kb_deps(KeywordReranker("")),  # M6.1: SOP-GEN-01 answers from the KB
    )
    assert run.sop_results[0]["sop_id"] == "SOP-GEN-01"
    assert run.result.review_reason is None  # the SOP itself ends cleanly
    # M6.3: its draft cannot go to an unverified sender: the send gate holds it (flag, event and
    # human_review `unverified_sender`, as for every unverified sender), nothing is sent
    assert run.ticket.flags == ["unverified_sender"]
    assert len(run.events_of("ticket.unverified_sender")) == 1
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "unverified_sender")


async def test_a_spoofed_threaded_reply_gets_the_reason_in_its_run_and_the_reply_flag_only(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    ticket = await buyer_ticket(intake)
    run = await run_mail(intake, mcp, mid="us-3", ticket=ticket, auth_results=FAILING_AUTH_RESULTS)
    assert run.result.review_reason == "unverified_sender"
    t = run.ticket
    assert t.flags == ["unverified_reply"]  # one flag for this message, not two
    assert run.events_of("ticket.unverified_sender") == []
    assert len(run.events_of("ticket.unverified_reply")) == 1
    # frozen, as for every outsider's reply
    assert (t.status, t.status_reason, t.priority) == ("triaged", None, "normal")
    assert t.sla_due_at == FIXED_NOW + timedelta(days=1)
    assert t.updated_at == FIXED_NOW - timedelta(hours=3)


async def test_a_verified_sender_never_gets_the_reason_or_the_flag(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    run = await run_mail(intake, mcp, mid="us-4")
    assert run.result.review_reason is None and run.ticket.flags == []
    assert run.events_of("ticket.unverified_sender") == []
