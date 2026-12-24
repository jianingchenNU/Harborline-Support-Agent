# ruff: noqa: F811, F401
"""M7b.3: a person answers a ticket they have taken. The scenarios "A supervisor confirms an amount
in his own reply" and "A person answers a ticket the agent declined to answer" of
15_console_replies.feature, on the real app and the real send job."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest

from agent.drafting.render import SIGNATURES
from fakes.m7b5_env import add_draft, add_event, add_message, add_ticket
from fakes.m7b6_env import (
    ReleaseWorker,
    address_of,
    answer,
    decisions,
    draft_row,
    events,
    released,
    replies_to,
    ticket_of,
)
from fakes.m54b_env import Env, SigningKeys, User, eur
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration

TEXT = "Hello Anna, we looked at your photos. Please keep the cups for now."


async def taken(env: Env, who: User, **ticket: Any) -> tuple[Any, Any]:
    """A ticket the agent declined to answer (no draft), taken by `who`."""
    values = {"status": "in_progress", "status_reason": None, "flags": ["human_requested"]}
    ticket_id = await add_ticket(env, **{**values, "assignee_id": str(who.id), **ticket})
    return ticket_id, await add_message(env, ticket_id)


async def reply(
    env: Env, who: User, ticket: Any, message: Any, text: str = TEXT, **body: Any
) -> httpx.Response:
    sent = {"reply_id": str(uuid.uuid4()), "message_id": str(message), "reply_text": text, **body}
    return await env.call(who, "POST", f"/v1/tickets/{ticket}/replies", sent)


async def test_a_reply_sent_twice_is_one_mail_that_names_no_ai(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message = await taken(env, lee)
    # three automatic replies in 24 hours do not stop a person
    await replies_to(env, await address_of(env, message))
    target = await env.call(lee, "GET", f"/v1/tickets/{ticket}/reply-target")
    to_addr = await address_of(env, message)
    assert target.json() == {"message_id": str(message), "to_addr": to_addr}

    reply_id = str(uuid.uuid4())
    for _ in range(2):
        got = await reply(env, lee, ticket, message, reply_id=reply_id)
        assert answer(got) == released(reply_id)
    worker = ReleaseWorker(env)
    for draft in env.enqueuer.releases:
        await worker.run(draft)
    (mail,) = worker.outbound.sent
    assert mail.to == to_addr
    assert mail.body_text == f"{TEXT}\n\n--\nHarborline Customer Support"
    (event,) = await events(env, ticket, "reply.written")
    assert event["actor"] == f"user:{lee.id}"
    assert event["payload"] == {"draft_id": reply_id, "message_id": str(message)}
    assert len(await decisions(env, reply_id)) == 1
    row = await ticket_of(env, ticket)
    assert (row["status"], row["assignee_id"]) == ("awaiting_customer", str(lee.id))


async def test_a_supervisor_confirms_an_amount_in_an_own_reply(env: Env) -> None:
    sam = await env.user(["supervisor"])
    ticket, message = await taken(env, sam)
    money = {"amount_minor": 9600, "currency": "EUR"}
    text = "We will credit EUR 96.00."
    got = await reply(env, sam, ticket, message, text)
    assert (got.status_code, got.json()["error"]) == (422, "reply_text_rejected")
    assert got.json()["findings"][0]["confirmable"] == money
    assert env.enqueuer.releases == []
    got = await reply(env, sam, ticket, message, text, confirmed_amounts=[money])
    assert got.status_code == 200, got.text
    (event,) = await events(env, ticket, "reply.written")
    assert (event["actor"], event["payload"]["confirmed_amounts"]) == (f"user:{sam.id}", [money])


async def test_only_the_owner_writes_and_only_to_a_verified_contact(env: Env) -> None:
    lee, kim = await env.user(["specialist"]), await env.user(["specialist"])
    ticket, message = await taken(env, lee)
    got = await reply(env, kim, ticket, message)
    assert (got.status_code, got.json()["error"]) == (403, "not_ticket_owner")

    # a newer message of somebody else never becomes the address
    await add_message(env, ticket, 30, sender_verified=False, buyer_id=None)
    target = await env.call(lee, "GET", f"/v1/tickets/{ticket}/reply-target")
    assert target.json()["to_addr"] == await address_of(env, message)
    unknown = await add_ticket(env, status="in_progress", assignee_id=str(lee.id), buyer_id=None)
    stranger = await add_message(env, unknown, sender_verified=False, buyer_id=None)
    got = await reply(env, lee, unknown, stranger)
    assert answer(got) == (409, {"error": "no_verified_address"})


async def test_the_data_of_another_customer_is_refused(env: Env) -> None:
    lee = await env.user(["specialist"])
    ticket, message = await taken(env, lee)
    text = "Please write to mia.keller@another-shop.example about it."
    got = await reply(env, lee, ticket, message, text)
    assert (got.status_code, got.json()["findings"][0]["check"]) == (422, "other_party_pii")


async def test_a_reply_is_held_when_somebody_else_took_the_ticket(env: Env) -> None:
    lee, kim = await env.user(["specialist"]), await env.user(["specialist"])
    ticket, message = await taken(env, lee)
    reply_id = uuid.uuid4()
    await reply(env, lee, ticket, message, reply_id=str(reply_id))
    await env.set_ticket(ticket, assignee_id=str(kim.id))
    worker = ReleaseWorker(env)
    assert await worker.run(reply_id) == "held"
    assert worker.outbound.sent == []
    assert (await draft_row(env, reply_id))["status"] == "held"


async def test_an_escalated_ticket_keeps_its_status(env: Env) -> None:
    cora = await env.user(["compliance"])
    ticket, message = await taken(env, cora, status="escalated", status_reason="legal")
    reply_id = str(uuid.uuid4())
    assert (await reply(env, cora, ticket, message, reply_id=reply_id)).status_code == 200
    assert await ReleaseWorker(env).run(reply_id) == "sent"
    assert (await ticket_of(env, ticket))["status"] == "escalated"


async def test_the_agents_promise_of_an_action_nobody_approved_is_refused(env: Env) -> None:
    """The gate review of M7b: a takeover ends the request, so its amount was never approved."""
    lee = await env.user(["specialist"])
    ticket = await add_ticket(env, status="awaiting_approval", status_reason=None, flags=[])
    message = await add_message(env, ticket)
    await env.request(ticket_id=ticket, message_id=message)
    promise = "We will credit EUR 1,150.00."
    body = f"{promise}\n\n--\n{SIGNATURES['en']}"
    await add_draft(env, ticket, message, body_text=body, status="ready")
    assert (await env.takeover(lee, ticket)).status_code == 200
    got = await reply(env, lee, ticket, message, text=promise)
    assert got.status_code == 422, got.text
    assert "EUR 1,150.00" in [f["passage"] for f in got.json()["findings"]]
    assert env.enqueuer.releases == []


async def test_after_a_lowered_amount_only_the_executed_one_may_be_promised(env: Env) -> None:
    """The check of the fixes: the agent wrote no new draft after the approver's change."""
    lee, sam = await env.user(["specialist"]), await env.user(["supervisor"])
    ticket = await add_ticket(env, status="awaiting_approval", status_reason=None, flags=[])
    message = await add_message(env, ticket)
    req = await env.request(ticket_id=ticket, message_id=message)
    promise = "We will credit EUR 1,150.00."
    body = f"{promise}\n\n--\n{SIGNATURES['en']}"
    await add_draft(env, ticket, message, body_text=body, status="ready")
    assert (await env.edit(sam, req, eur("1000.00"))).status_code == 200
    done = {"approval_id": str(req.id), "round": 0, "action_index": 0, "outcome": "ok"}
    await add_event(env, ticket, "action.executed", done, 0)
    await env.set_ticket(ticket, status="in_progress", assignee_id=str(lee.id))
    assert (await reply(env, lee, ticket, message, text=promise)).status_code == 422
    got = await reply(env, lee, ticket, message, text="We will credit EUR 1,000.00.")
    assert got.status_code == 200, got.text
