# ruff: noqa: PT018, E501
"""M6.5a (owner ruling 1), behaviour: the handoff routes the ticket to a person.

- A draft with `handoff` = a reason: the draft is stored as usual (the reply may say a colleague
  will follow up), and the ticket ends `human_review` with status reason = the handoff reason
  (`conflicting_records` | `missing_data` | `needs_specialist`), never resolved; ONE notification
  `{recipient: "pool:specialist", kind: "handoff"}` per message and ONE ticket event
  `ticket.handoff` {message_id, reason, pool: "specialist"} (actor `system`).
- A draft without handoff whose body holds follow-up wording gets the code finding
  `follow_up_without_handoff` (`agent.drafting.followup`): one redraft with `[finding:...]`
  feedback, then `human_review` / `guard_failed` and no send; a redraft without the wording is
  sent. No Haiku call is made while a code finding stands.
- A process statement ("we will send the documents once issued") is no follow-up.
- `not_covered` (KB-only draft) wins over a handoff: `no_grounding`, no handoff notification.
New notification kind `handoff` may need the migration of the `notifications.kind` check.
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes.intake_env import IntakeEnv
from fakes.m61_env import (
    PO,
    KeywordReranker,
    any_outbound,
    draft_payload,
    drafts_if_table,
    drive,
    ingest_kb,
    paragraph,
    reply_outbound,
    rows,
)
from fakes.m62b_env import guard_requests, reset_guard

pytestmark = pytest.mark.integration

STATUS_BODY = f"Hello,\n\nWhere is our order with PO {PO}?\n"
REASONS = ["conflicting_records", "missing_data", "needs_specialist"]
PROMISE = "A colleague will follow up with you."


@pytest.fixture(autouse=True)
def _guard() -> None:
    reset_guard()


def answer(text: str, handoff: str | None = None) -> dict[str, Any]:
    return draft_payload([paragraph("order_status", text)], handoff=handoff)


async def notifications(env: IntakeEnv, ticket_id: Any) -> list[dict[str, Any]]:
    return await rows(
        env,
        "SELECT recipient, kind FROM app.notifications WHERE ticket_id = :t ORDER BY recipient, kind",
        t=ticket_id,
    )


def of_type(events: list[Any], type_: str) -> list[Any]:
    return [e for e in events if e.type == type_]


@pytest.mark.parametrize("reason", REASONS)
async def test_a_handoff_ends_in_human_review_with_its_reason_and_a_notification(
    intake: IntakeEnv, reason: str
) -> None:
    run = await drive(
        intake, STATUS_BODY, answers=[answer(f"Your order is in production. {PROMISE}", reason)]
    )
    tid = run.ids["ticket_id"]
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", reason)
    assert run.result.review_reason == reason
    (draft,) = await drafts_if_table(intake, tid)
    assert draft["status"] in ("ready", "held") and PROMISE in draft["body_text"]
    assert [n for n in await notifications(intake, tid) if n["kind"] == "handoff"] == [
        {"recipient": "pool:specialist", "kind": "handoff"}
    ]
    events = await intake.events_of(tid)
    (event,) = of_type(events, "ticket.handoff")
    assert event.payload == {
        "message_id": str(run.ids["message_id"]),
        "reason": reason,
        "pool": "specialist",
    }
    assert event.actor == "system"


async def test_no_handoff_and_no_follow_up_resolves_as_before(intake: IntakeEnv) -> None:
    run = await drive(intake, STATUS_BODY, answers=[answer("Your order is in production.")])
    tid = run.ids["ticket_id"]
    assert run.ticket.status != "human_review"
    assert [n for n in await notifications(intake, tid) if n["kind"] == "handoff"] == []
    assert of_type(await intake.events_of(tid), "ticket.handoff") == []
    assert len(await reply_outbound(intake, tid)) == 1


async def test_follow_up_wording_without_a_handoff_is_redrafted_once_and_then_sent(
    intake: IntakeEnv,
) -> None:
    run = await drive(
        intake,
        STATUS_BODY,
        answers=[
            answer(f"Your order is in production. {PROMISE}"),
            answer("Your order is in production."),
        ],
    )
    assert len(run.requests) == 2
    from fakes.m61_env import human_text

    assert "[finding:follow_up_without_handoff]" in human_text(run.requests[1])
    assert "[finding:" not in human_text(run.requests[0])
    tid = run.ids["ticket_id"]
    assert len(await reply_outbound(intake, tid)) == 1
    assert run.ticket.status != "human_review"
    assert guard_requests(run.fast) != [], "the Haiku guard runs only on the clean redraft"


async def test_follow_up_wording_twice_ends_in_guard_failed_without_a_send(
    intake: IntakeEnv,
) -> None:
    text = f"Your order is in production. {PROMISE}"
    run = await drive(intake, STATUS_BODY, answers=[answer(text), answer(text)])
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "guard_failed")
    assert await any_outbound(intake, run.ids["ticket_id"]) == []
    assert guard_requests(run.fast) == [], "a code finding stands: no Haiku call"
    assert len(run.requests) == 2


async def test_a_handoff_makes_the_follow_up_wording_legitimate(intake: IntakeEnv) -> None:
    run = await drive(
        intake,
        STATUS_BODY,
        answers=[answer(f"The records disagree. {PROMISE}", "conflicting_records")],
    )
    assert len(run.requests) == 1, "no finding, no redraft"
    assert run.ticket.status_reason == "conflicting_records"


async def test_a_process_statement_is_not_a_follow_up(intake: IntakeEnv) -> None:
    text = "We will send the documents once they are issued. Your order is in production."
    run = await drive(intake, STATUS_BODY, answers=[answer(text)])
    assert len(run.requests) == 1 and run.ticket.status != "human_review"


async def test_not_covered_wins_over_a_handoff(intake: IntakeEnv) -> None:
    await ingest_kb(intake)
    out = draft_payload(
        [paragraph("customs_duties_inquiry", "A colleague will follow up.")],
        handoff="needs_specialist",
    )
    out["coverage"] = "not_covered"
    run = await drive(
        intake,
        "Under DAP, who pays import VAT in Germany?",
        intent="customs_duties_inquiry",
        kb=KeywordReranker("import vat", "dap", "duties"),
        answers=[out],
    )
    tid = run.ids["ticket_id"]
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "no_grounding")
    assert [n for n in await notifications(intake, tid) if n["kind"] == "handoff"] == []
    assert of_type(await intake.events_of(tid), "ticket.handoff") == []
