"""M5.1c: the creating message of a LINKED ticket is recognised.

`agent.deps.message_created_ticket` (M3) read only the first two events of a ticket, so for a
linked ticket (`ticket.created`, `ticket.linked`, `message.received`) the creating message was
not recognised. Intended rule pinned here (coordinator ruling, M5.1c follow-up): the creating
message of a ticket is the first `message.received` after `ticket.created`, with only
`ticket.linked` allowed in between; any other event before it means "not the creator".

Consequence (plan §4.1, "Who may change a ticket"): the creating message is exempt while the
ticket has no buyer, so an UNVERIFIED creating message on a linked ticket is classified and
triaged like one on an unlinked ticket and is not flagged `unverified_reply`; a later reply is
still a reply.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent.deps import message_created_ticket
from common.tickets.events import append_event
from common.tickets.models import Message, Ticket
from fakes.contacts import BUYER_A
from fakes.intake_env import FIXED_NOW, IntakeEnv
from fakes.m51c_env import close_ticket, deliver

pytestmark = pytest.mark.integration

EVIL_AUTH = (
    "mx.harborline.example; spf=pass smtp.mailfrom=evil.example; dkim=pass header.d=evil.example",
)
STRANGER = "mallory@evil.example"


async def of_type(env: IntakeEnv, ticket_id: Any, type_: str) -> list[Any]:
    return [e for e in await env.events_of(ticket_id) if e.type == type_]


async def closed_ticket_with_buyer(env: IntakeEnv) -> Ticket:
    return await env.add_ticket(status="closed", buyer_id=BUYER_A, primary_intent="order_status")


async def assert_triaged_as_creator(env: IntakeEnv, ticket_id: Any) -> None:
    ticket = await env.ticket(ticket_id)
    # M5.2: the creating message is recognised (classification applied, no unverified_reply); an
    # unverified sender's SOP ends in human_review `unverified_sender` with the ticket flag of
    # that name (owner ruling 2026-12-19)
    assert (ticket.status, ticket.status_reason) == ("human_review", "unverified_sender")
    assert ticket.primary_intent == "order_status"
    assert ticket.priority is not None
    assert ticket.sla_due_at is not None
    assert ticket.flags == ["unverified_sender"]
    assert len(await of_type(env, ticket_id, "ticket.unverified_sender")) == 1
    assert await of_type(env, ticket_id, "ticket.unverified_reply") == []
    assert await of_type(env, ticket_id, "ticket.triaged") == []


async def test_a_webhook_linked_ticket_triages_its_unverified_creating_message(
    intake: IntakeEnv,
) -> None:
    old = await closed_ticket_with_buyer(intake)
    ids = await deliver(intake, "lk-a", ticket=old, sender=STRANGER, auth_results=EVIL_AUTH)
    assert ids["ticket_id"] != str(old.id)  # the webhook linked a new ticket
    types = [e.type for e in await intake.events_of(ids["ticket_id"])]
    assert types == ["ticket.created", "ticket.linked", "message.received"]

    await intake.process(ids["message_id"])

    await assert_triaged_as_creator(intake, ids["ticket_id"])


async def test_a_worker_moved_message_triages_as_the_creating_message_of_its_new_ticket(
    intake: IntakeEnv,
) -> None:
    old = await intake.add_ticket(status="awaiting_customer", buyer_id=BUYER_A)
    ids = await deliver(intake, "lk-b", ticket=old, sender=STRANGER, auth_results=EVIL_AUTH)
    assert ids["ticket_id"] == str(old.id)
    await close_ticket(intake, str(old.id))

    await intake.process(ids["message_id"])

    new_id = (await intake.message(ids["message_id"])).ticket_id
    assert new_id != old.id
    await assert_triaged_as_creator(intake, new_id)
    assert (await intake.ticket(old.id)).flags == []


async def test_a_later_unverified_reply_on_a_linked_ticket_is_still_a_reply(
    intake: IntakeEnv,
) -> None:
    old = await closed_ticket_with_buyer(intake)
    first = await deliver(intake, "lk-c1", ticket=old)  # verified creating message
    await intake.process(first["message_id"])
    linked = await intake.ticket(first["ticket_id"])
    assert linked.buyer_id == BUYER_A
    reply = await deliver(intake, "lk-c2", ticket=linked, sender=STRANGER, auth_results=EVIL_AUTH)
    assert reply["ticket_id"] == first["ticket_id"]

    await intake.process(reply["message_id"])

    assert "unverified_reply" in (await intake.ticket(first["ticket_id"])).flags
    (event,) = await of_type(intake, first["ticket_id"], "ticket.unverified_reply")
    assert event.payload["message_id"] == reply["message_id"]


async def test_a_reply_processed_before_the_creating_message_of_a_linked_ticket_is_a_reply(
    intake: IntakeEnv,
) -> None:
    old = await closed_ticket_with_buyer(intake)
    first = await deliver(intake, "lk-d1", ticket=old)
    linked = await intake.ticket(first["ticket_id"])
    reply = await deliver(intake, "lk-d2", ticket=linked, sender=STRANGER, auth_results=EVIL_AUTH)

    await intake.process(reply["message_id"])  # the queue order must not make it the creator

    assert "unverified_reply" in (await intake.ticket(first["ticket_id"])).flags
    assert len(await of_type(intake, first["ticket_id"], "ticket.unverified_reply")) == 1


@pytest.mark.parametrize(
    ("between", "creator"),
    [
        ([], True),
        (["ticket.linked"], True),
        (["ticket.status_changed"], False),
        (["ticket.linked", "ticket.status_changed"], False),
        (["ticket.status_changed", "ticket.linked"], False),
        (["sender.identified"], False),
    ],
)
async def test_the_rule_only_lets_ticket_linked_stand_between_created_and_received(
    intake: IntakeEnv, between: list[str], creator: bool
) -> None:
    ticket = await intake.add_ticket(status="new")
    message = Message(
        ticket_id=ticket.id,
        direction="inbound",
        channel="email",
        message_id="<lk-rule@nordhavn.example>",
        from_addr="anna.berg@nordhavn.example",
        to_addrs=[],
        received_at=FIXED_NOW,
    )
    async with intake.factory() as session:
        session.add(message)
        await session.flush()
        for type_ in ["ticket.created", *between, "message.received"]:
            payload = {"message_id": str(message.id)} if type_ == "message.received" else {}
            await append_event(
                session, ticket_id=ticket.id, type=type_, actor="system", payload=payload
            )
        row = await session.get(Ticket, ticket.id)
        assert row is not None
        assert await message_created_ticket(session, row, message) is creator
        await session.rollback()
