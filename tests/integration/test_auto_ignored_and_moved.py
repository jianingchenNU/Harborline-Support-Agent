"""M5.1c: `message.auto_ignored` and a buyer message that reaches a ticket closed between
webhook and worker. Real webhook, real worker job and graph, fake models, dev Postgres (rolled
back).

Owner note 2 (M5.1, ruling 2026-12-17): "a threaded automatic mail gets its own event
`message.auto_ignored` on the ticket." Plan: close_silently writes it (actor `system`, payload
`message_id` and the FR-INT-04 header reason) instead of the log line `auto_reply_ignored`.
Reading pinned here: payload is exactly {message_id, reason}; `reason` is a non-empty string
that names the header that made the mail automatic (`Auto-Submitted`, `Precedence`,
`X-Autoreply`, compared case-insensitively); the ticket is unchanged otherwise; an automatic
mail that created its own `new` ticket still closes it and writes no `message.auto_ignored`.

Owner note 3 (M5.1/M7, M3 gate round 4): "a message of the ticket's buyer that reaches a ticket
closed between webhook and worker ... is classified but nothing is applied and no human sees it.
Move such a message to a new linked ticket in the worker, as the webhook does for closed
tickets, or flag it with an event." Approved plan: the worker moves the message to a new linked
ticket exactly as the webhook would (one function in `common.tickets.service`:
`open_linked_ticket(session, previous, now) -> Ticket`, predicate
`routes_to_new_ticket(ticket, now) -> bool`); event `message.moved` on the old ticket (payload
`message_id`, `to_ticket_id`; actor `system`) and the usual `ticket.created` + `message.received`
on the new ticket; the run continues on the new ticket; applies to non-automatic messages; an
automatic mail on a ticket that is closed by then gets `message.auto_ignored`, no new ticket.
Reading pinned: "the same way the webhook links" includes the `ticket.linked` event
{previous_ticket_id, previous_ticket_no} on the new ticket.
"""

from __future__ import annotations

import importlib
from datetime import timedelta
from typing import Any

import pytest

from common.tickets.models import Ticket
from fakes.contacts import BUYER_A
from fakes.intake_env import FIXED_NOW, IntakeEnv
from fakes.m51c_env import AUTO_HEADERS, Snap, close_ticket, deliver, snap

pytestmark = pytest.mark.integration

AUTO_VARIANTS: dict[str, tuple[dict[str, str], str]] = {
    "auto_submitted": ({"Auto-Submitted": "auto-replied"}, "auto-submitted"),
    "precedence": ({"Precedence": "auto_reply"}, "precedence"),
    "x_autoreply": ({"X-Autoreply": "yes"}, "x-autoreply"),
}


async def of_type(env: IntakeEnv, ticket_id: Any, type_: str) -> list[Any]:
    return [e for e in await env.events_of(ticket_id) if e.type == type_]


async def open_ticket(env: IntakeEnv, status: str) -> Ticket:
    return await env.add_ticket(
        status=status,
        buyer_id=BUYER_A,
        primary_intent="order_status",
        priority="normal",
        sla_due_at=FIXED_NOW + timedelta(days=1),
        updated_at=FIXED_NOW - timedelta(hours=3),
    )


# --- A. message.auto_ignored -------------------------------------------------------------------
@pytest.mark.parametrize("status", ["new", "triaged", "awaiting_customer", "resolved", "closed"])
async def test_a_threaded_automatic_mail_gets_one_auto_ignored_event(
    intake: IntakeEnv, status: str
) -> None:
    ticket = await open_ticket(intake, "awaiting_customer" if status == "closed" else status)
    ids = await deliver(intake, "auto-th-1", ticket=ticket, extra_headers=AUTO_HEADERS)
    assert ids["ticket_id"] == str(ticket.id)  # threaded onto the existing ticket
    if status == "closed":  # closed between webhook and worker: still no new ticket
        await close_ticket(intake, ids["ticket_id"])
    before = await snap(intake, ticket.id)
    tickets_before = await intake.count_tickets()

    await intake.process(ids["message_id"], classify=[])

    assert await snap(intake, ticket.id) == before  # nothing else changed on the ticket
    assert await intake.count_tickets() == tickets_before
    (event,) = await of_type(intake, ticket.id, "message.auto_ignored")
    assert event.actor == "system"
    assert set(event.payload) == {"message_id", "reason"}
    assert event.payload["message_id"] == ids["message_id"]
    assert isinstance(event.payload["reason"], str)
    assert event.payload["reason"]
    assert "auto-submitted" in event.payload["reason"].lower()
    assert (await intake.message(ids["message_id"])).ticket_id == ticket.id


@pytest.mark.parametrize("variant", AUTO_VARIANTS)
async def test_the_reason_names_the_header_that_made_the_mail_automatic(
    intake: IntakeEnv, variant: str
) -> None:
    headers, name = AUTO_VARIANTS[variant]
    ticket = await open_ticket(intake, "awaiting_customer")
    ids = await deliver(intake, f"auto-th-{variant}", ticket=ticket, extra_headers=headers)
    await intake.process(ids["message_id"], classify=[])
    (event,) = await of_type(intake, ticket.id, "message.auto_ignored")
    assert name in event.payload["reason"].lower()


async def test_automatic_mail_that_created_its_own_new_ticket_closes_it_without_the_event(
    intake: IntakeEnv,
) -> None:
    ids = await deliver(intake, "auto-own-1", extra_headers=AUTO_HEADERS)
    await intake.process(ids["message_id"], classify=[])
    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("closed", "auto_reply_or_noise")
    assert await of_type(intake, ids["ticket_id"], "message.auto_ignored") == []


async def test_a_second_automatic_mail_on_the_ticket_it_could_not_close_gets_its_own_event(
    intake: IntakeEnv,
) -> None:
    """The creating mail is not processed yet, a second automatic mail is: the order of the queue
    must not decide (close_silently's docstring); the second one is ignored with an event."""
    first = await deliver(intake, "auto-q-1", extra_headers=AUTO_HEADERS)
    ticket = await intake.ticket(first["ticket_id"])
    second = await deliver(intake, "auto-q-2", ticket=ticket, extra_headers=AUTO_HEADERS)
    await intake.process(second["message_id"], classify=[])
    (event,) = await of_type(intake, first["ticket_id"], "message.auto_ignored")
    assert event.payload["message_id"] == second["message_id"]
    assert (await intake.ticket(first["ticket_id"])).status == "new"


def test_the_replaced_log_line_is_gone_from_close_silently() -> None:
    from pathlib import Path

    import agent.nodes.close_silently as node

    assert "auto_reply_ignored" not in Path(node.__file__).read_text(encoding="utf-8")


# --- B. a buyer message reaches a ticket closed between webhook and worker --------------------
async def assert_moved(
    env: IntakeEnv, old: Ticket, old_before: Snap, ids: dict[str, Any], *, tickets_before: int
) -> Ticket:
    """The shared expectations of every 'closed between webhook and worker' scenario."""
    message = await env.message(ids["message_id"])
    assert message.ticket_id != old.id, "the message must move to a new ticket"
    new = await env.ticket(message.ticket_id)
    assert await env.count_tickets() == tickets_before + 1
    assert message.processed_at is not None

    # the new ticket is linked to the old one exactly as the webhook links
    assert new.id != old.id
    assert new.ticket_no != old.ticket_no
    created = await of_type(env, new.id, "ticket.created")
    linked = await of_type(env, new.id, "ticket.linked")
    received = [
        e
        for e in await of_type(env, new.id, "message.received")
        if e.payload.get("message_id") == ids["message_id"]
    ]
    assert len(created) == len(linked) == len(received) == 1
    assert created[0].actor == linked[0].actor == received[0].actor == "system"
    assert created[0].payload == {"ticket_no": new.ticket_no}
    assert linked[0].payload == {
        "previous_ticket_id": str(old.id),
        "previous_ticket_no": old.ticket_no,
    }

    # the old ticket: one event, no other change
    (moved,) = await of_type(env, old.id, "message.moved")
    assert moved.actor == "system"
    assert moved.payload == {"message_id": ids["message_id"], "to_ticket_id": str(new.id)}
    assert await snap(env, old.id) == old_before

    # the run went on on the new ticket: classified and triaged there, nothing of it on the old
    (classified,) = await of_type(env, new.id, "message.classified")
    assert classified.payload["message_id"] == ids["message_id"]
    (triaged,) = await of_type(env, new.id, "ticket.triaged")
    assert triaged.payload["message_id"] == ids["message_id"]
    assert (new.status, new.primary_intent) == ("resolved", "order_status")
    assert new.buyer_id == BUYER_A  # the sender was verified on the new ticket
    for type_ in ("message.classified", "ticket.triaged", "sender.identified"):
        assert [
            e
            for e in await of_type(env, old.id, type_)
            if e.payload.get("message_id") == ids["message_id"]
        ] == []
    return new


async def test_a_reply_onto_a_ticket_created_by_automatic_mail_moves_to_a_new_linked_ticket(
    intake: IntakeEnv,
) -> None:
    """The M3 gate round 4 case: the buyer replied onto a ticket still `new`; the worker then
    closes it (automatic mail) before it reaches the reply."""
    auto = await deliver(intake, "mv-auto-1", extra_headers=AUTO_HEADERS)
    old = await intake.ticket(auto["ticket_id"])
    reply = await deliver(intake, "mv-reply-1", in_reply_to=auto["rfc_message_id"])
    assert reply["ticket_id"] == auto["ticket_id"]  # threaded while the ticket was `new`
    await intake.process(auto["message_id"], classify=[])
    assert (await intake.ticket(old.id)).status == "closed"
    old_before = await snap(intake, old.id)
    tickets_before = await intake.count_tickets()

    await intake.process(reply["message_id"])

    await assert_moved(intake, old, old_before, reply, tickets_before=tickets_before)


async def test_a_reply_onto_a_ticket_a_human_closed_moves_to_a_new_linked_ticket(
    intake: IntakeEnv,
) -> None:
    old = await open_ticket(intake, "awaiting_customer")
    reply = await deliver(intake, "mv-reply-2", ticket=old)
    assert reply["ticket_id"] == str(old.id)
    await close_ticket(intake, str(old.id))
    old_before = await snap(intake, old.id)
    tickets_before = await intake.count_tickets()

    await intake.process(reply["message_id"])

    new = await assert_moved(intake, old, old_before, reply, tickets_before=tickets_before)
    assert [m.id for m in await intake.messages_of(old.id, "inbound")] == []
    assert [str(m.id) for m in await intake.messages_of(new.id, "inbound")] == [reply["message_id"]]


async def test_a_reply_onto_a_ticket_resolved_more_than_14_days_ago_moves_the_same_way(
    intake: IntakeEnv,
) -> None:
    """Resolved 13 days ago when the webhook stored the reply (inside the window), 15 days ago
    when the worker gets to it: `routes_to_new_ticket(ticket, now)` at the worker's `now`."""
    old = await intake.add_ticket(
        status="resolved",
        buyer_id=BUYER_A,
        primary_intent="order_status",
        priority="normal",
        updated_at=FIXED_NOW - timedelta(days=13),
    )
    reply = await deliver(intake, "mv-reply-3", ticket=old)
    assert reply["ticket_id"] == str(old.id)
    old_before = await snap(intake, old.id)
    tickets_before = await intake.count_tickets()
    intake.now = FIXED_NOW + timedelta(days=2)

    await intake.process(reply["message_id"])

    await assert_moved(intake, old, old_before, reply, tickets_before=tickets_before)


async def test_a_reply_inside_the_window_is_not_moved(intake: IntakeEnv) -> None:
    old = await intake.add_ticket(
        status="resolved",
        buyer_id=BUYER_A,
        primary_intent="order_status",
        updated_at=FIXED_NOW - timedelta(days=13),
    )
    reply = await deliver(intake, "mv-reply-4", ticket=old)
    tickets_before = await intake.count_tickets()
    await intake.process(reply["message_id"])
    assert await intake.count_tickets() == tickets_before
    assert (await intake.message(reply["message_id"])).ticket_id == old.id
    assert await of_type(intake, old.id, "message.moved") == []


async def test_redelivery_of_the_job_after_the_move_is_a_no_op(intake: IntakeEnv) -> None:
    old = await open_ticket(intake, "awaiting_customer")
    reply = await deliver(intake, "mv-reply-5", ticket=old)
    await close_ticket(intake, str(old.id))
    await intake.process(reply["message_id"])
    new_id = (await intake.message(reply["message_id"])).ticket_id
    counts = (
        await intake.count_tickets(),
        await intake.count_events(),
        len(await intake.events_of(new_id)),
    )

    assert await intake.run_worker(reply["message_id"]) == "already_processed"

    assert counts == (
        await intake.count_tickets(),
        await intake.count_events(),
        len(await intake.events_of(new_id)),
    )
    assert len(await of_type(intake, old.id, "message.moved")) == 1


async def test_an_automatic_mail_that_finds_its_ticket_closed_is_ignored_not_moved(
    intake: IntakeEnv,
) -> None:
    old = await open_ticket(intake, "awaiting_customer")
    auto = await deliver(intake, "mv-auto-2", ticket=old, extra_headers=AUTO_HEADERS)
    await close_ticket(intake, str(old.id))
    tickets_before = await intake.count_tickets()
    await intake.process(auto["message_id"], classify=[])
    assert await intake.count_tickets() == tickets_before
    assert await of_type(intake, old.id, "message.moved") == []
    (event,) = await of_type(intake, old.id, "message.auto_ignored")
    assert event.payload["message_id"] == auto["message_id"]
    assert (await intake.message(auto["message_id"])).ticket_id == old.id


# --- the service functions the webhook and the worker share -----------------------------------
async def test_open_linked_ticket_writes_what_the_webhook_wrote(intake: IntakeEnv) -> None:
    open_linked_ticket: Any = importlib.import_module("common.tickets.service").open_linked_ticket

    previous = await open_ticket(intake, "closed")
    previous_before = await snap(intake, previous.id)
    async with intake.factory() as session:
        prev = await session.get(Ticket, previous.id)
        assert prev is not None
        new = await open_linked_ticket(session, prev, FIXED_NOW)
        await session.commit()
        new_id, new_no = new.id, new.ticket_no
    ticket = await intake.ticket(new_id)
    assert (ticket.status, ticket.created_at, ticket.updated_at) == ("new", FIXED_NOW, FIXED_NOW)
    assert new_no is not None
    assert new_no != previous.ticket_no
    events = await intake.events_of(new_id)
    assert [(e.type, e.actor) for e in events] == [
        ("ticket.created", "system"),
        ("ticket.linked", "system"),
    ]
    assert events[0].payload == {"ticket_no": new_no}
    assert events[1].payload == {
        "previous_ticket_id": str(previous.id),
        "previous_ticket_no": previous.ticket_no,
    }
    assert await snap(intake, previous.id) == previous_before
    assert await intake.events_of(previous.id) == []
