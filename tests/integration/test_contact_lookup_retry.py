# ruff: noqa: PT018
"""M5.2 part 2a: a contact-lookup outage is retried with backoff, then flagged `lookup_unavailable`.

Owner ruling 2026-12-17 at the M3 merge, M5.2 note in tasks.md: "a contact-lookup outage on a
threaded reply is retried with backoff; if it still fails the message is flagged
`lookup_unavailable`, not `unverified_reply`." Changelog v1.1.15, "How M5a meets the owner
notes": "3 retries with backoff (1, 2, 4 s), then ticket flag `lookup_unavailable` plus event,
not `unverified_reply`."

Interface fixed for the implementer:
- `agent.deps.GraphDeps.sleep: Callable[[float], Awaitable[None]]`, default `asyncio.sleep`:
  how `identify_sender` waits between attempts (tests inject a recorder, nothing really sleeps);
- the lookup is tried 4 times (the first call and 3 retries), waiting 1, 2 and 4 seconds before
  retries 1, 2 and 3 (no wait after the last failure); only `common.errors.Unavailable` is
  retried; a clean "no such contact" answer is final at once;
- after the last failure: run goes on as today (message not verified, review reason
  `erp_unavailable`, no classification), plus ticket flag `lookup_unavailable` (once) and one
  event `ticket.lookup_unavailable` (actor `system`, payload exactly `{"message_id"}`) per
  message; NEVER `ticket.unverified_reply` or the flag `unverified_reply` for that message;
- the ticket's status is untouched when the message may not change the ticket (a threaded
  reply), exactly as for any outsider; a lookup that succeeds on a retry leaves no flag, no
  event and verifies the sender as usual.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from fakes.contacts import ANNA, BUYER_A
from fakes.intake_env import FIXED_NOW, IntakeEnv
from fakes.m51c_env import deliver
from fakes.m52_env import EVIL_AUTH, STRANGER, FlakyContacts
from fakes.sop_env import SleepRecorder

pytestmark = pytest.mark.integration

BACKOFF = [1.0, 2.0, 4.0]


async def triaged_ticket(env: IntakeEnv) -> Any:
    return await env.add_ticket(
        status="triaged",
        buyer_id=BUYER_A,
        primary_intent="order_status",
        priority="normal",
        sla_due_at=FIXED_NOW + timedelta(days=1),
        updated_at=FIXED_NOW - timedelta(hours=3),
    )


async def of_type(env: IntakeEnv, ticket_id: Any, type_: str) -> list[Any]:
    return [e for e in await env.events_of(ticket_id) if e.type == type_]


async def reply(
    env: IntakeEnv,
    ticket: Any,
    mid: str,
    contacts: Any,
    sleep: SleepRecorder,
    **kw: Any,
) -> tuple[dict[str, Any], Any]:
    ids = await deliver(env, mid, ticket=ticket, **kw)
    return ids, await env.process(ids["message_id"], contacts=contacts, sleep=sleep)


# --- retries and backoff -----------------------------------------------------------------------
async def test_a_lookup_that_keeps_failing_is_tried_four_times_with_1_2_4_seconds(
    intake: IntakeEnv,
) -> None:
    ticket = await triaged_ticket(intake)
    contacts, sleep = FlakyContacts(), SleepRecorder()
    ids, result = await reply(intake, ticket, "lr-1", contacts, sleep)
    assert sleep.delays == BACKOFF
    assert contacts.calls == [ANNA] * 4  # the first call and three retries
    assert result.review_reason == "erp_unavailable"
    assert result.sender is not None and result.sender["verified"] is False
    assert "classify" not in result.path
    message = await intake.message(ids["message_id"])
    assert message.processed_at is not None and message.sender_verified is False


async def test_the_flag_and_the_event_name_the_message_and_it_is_not_an_unverified_reply(
    intake: IntakeEnv,
) -> None:
    ticket = await triaged_ticket(intake)
    ids, _ = await reply(intake, ticket, "lr-2", FlakyContacts(), SleepRecorder())
    row = await intake.ticket(ticket.id)
    assert row.flags == ["lookup_unavailable"]  # and nothing else: no `unverified_reply`
    (event,) = await of_type(intake, ticket.id, "ticket.lookup_unavailable")
    assert event.actor == "system"
    assert event.payload == {"message_id": ids["message_id"]}
    assert await of_type(intake, ticket.id, "ticket.unverified_reply") == []
    # a threaded reply that may not change the ticket: its status and fields stay
    assert (row.status, row.status_reason, row.priority) == ("triaged", None, "normal")
    assert row.sla_due_at == FIXED_NOW + timedelta(days=1)
    assert row.updated_at == FIXED_NOW - timedelta(hours=3)


async def test_a_new_ticket_whose_first_message_meets_the_outage_is_flagged_too(
    intake: IntakeEnv,
) -> None:
    sleep = SleepRecorder()
    ids = await deliver(intake, "lr-3")
    result = await intake.process(ids["message_id"], contacts=FlakyContacts(), sleep=sleep)
    assert sleep.delays == BACKOFF
    row = await intake.ticket(ids["ticket_id"])
    assert (row.status, row.status_reason) == ("human_review", "erp_unavailable")
    assert row.flags == ["lookup_unavailable"]
    (event,) = await of_type(intake, row.id, "ticket.lookup_unavailable")
    assert event.payload == {"message_id": ids["message_id"]}
    assert result.review_reason == "erp_unavailable"


@pytest.mark.parametrize("failures", [1, 2, 3])
async def test_a_lookup_that_answers_on_a_retry_verifies_the_sender_and_flags_nothing(
    intake: IntakeEnv, failures: int
) -> None:
    ticket = await triaged_ticket(intake)
    contacts, sleep = FlakyContacts(failures), SleepRecorder()
    ids, result = await reply(intake, ticket, f"lr-ok-{failures}", contacts, sleep)
    assert sleep.delays == BACKOFF[:failures]
    assert len(contacts.calls) == failures + 1
    assert result.sender is not None and result.sender["verified"] is True
    message = await intake.message(ids["message_id"])
    assert (message.sender_verified, message.buyer_id) == (True, BUYER_A)
    row = await intake.ticket(ticket.id)
    assert row.flags == []
    assert await of_type(intake, ticket.id, "ticket.lookup_unavailable") == []
    assert await of_type(intake, ticket.id, "ticket.unverified_reply") == []
    assert result.review_reason is None
    assert "classify" in result.path


async def test_a_lookup_that_answers_at_once_never_sleeps(intake: IntakeEnv) -> None:
    ticket = await triaged_ticket(intake)
    contacts, sleep = FlakyContacts(0), SleepRecorder()
    _, result = await reply(intake, ticket, "lr-fast", contacts, sleep)
    assert sleep.delays == [] and len(contacts.calls) == 1
    assert result.sender is not None and result.sender["verified"] is True


async def test_an_unknown_sender_is_final_at_once_and_stays_an_unverified_reply(
    intake: IntakeEnv,
) -> None:
    ticket = await triaged_ticket(intake)
    contacts, sleep = FlakyContacts(0), SleepRecorder()
    ids, result = await reply(
        intake, ticket, "lr-stranger", contacts, sleep, sender=STRANGER, auth_results=EVIL_AUTH
    )
    assert sleep.delays == [] and contacts.calls == [STRANGER]  # "not found" is an answer
    row = await intake.ticket(ticket.id)
    assert row.flags == ["unverified_reply"]
    (event,) = await of_type(intake, ticket.id, "ticket.unverified_reply")
    assert event.payload["message_id"] == ids["message_id"]
    assert await of_type(intake, ticket.id, "ticket.lookup_unavailable") == []
    assert result.sender is not None and result.sender["verified"] is False


# --- once per ticket, one event per message ----------------------------------------------------
async def test_two_messages_set_the_flag_once_and_write_two_events(intake: IntakeEnv) -> None:
    ticket = await triaged_ticket(intake)
    sent: list[str] = []
    for n in range(2):
        ids, _ = await reply(intake, ticket, f"lr-two-{n}", FlakyContacts(), SleepRecorder())
        sent.append(ids["message_id"])
    row = await intake.ticket(ticket.id)
    assert row.flags == ["lookup_unavailable"]
    events = await of_type(intake, ticket.id, "ticket.lookup_unavailable")
    assert [e.payload["message_id"] for e in events] == sent
    assert await of_type(intake, ticket.id, "ticket.unverified_reply") == []
    for mid in sent:
        assert (await intake.message(mid)).processed_at is not None
