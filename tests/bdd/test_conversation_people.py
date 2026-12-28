# ruff: noqa: F403, PT018
"""features/19_conversations.feature, the two scenarios in which a person finishes a ticket (M10.3,
M10.4). The tickets are made by the real graph (fake models), the people act through the API with
their console session, and the jobs the API queued are run as the queue would run them. "Exactly one
email" counts everything the worker sent, in the run and in the job."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from pytest_bdd import given, parsers, scenario, when

from common.tickets.priority import priority_rank
from fakes.console_steps import *  # the shared steps
from fakes.console_steps import Console, sign_in
from fakes.m7b6_env import path, replies_to, ticket_of
from fakes.m54b_env import SigningKeys
from fakes.m54c_env import World
from fakes.m55_env import SANCTIONS_TEXT
from fakes.reply_steps import get, post, run_queued_jobs
from fakes.sop_env import SopScriptModel, classification_for

FEATURE = "19_conversations.feature"
BUYER = "B-10421"
OWN = "Hello Anna,\n\nWe cannot ship to that port. Your order stays as it is."


@scenario(FEATURE, "A person may send a reply over the limit")
def test_a_person_may_send_over_the_limit() -> None: ...


@scenario(FEATURE, "An escalated ticket is urgent, and compliance can finish it")
def test_compliance_finishes_an_escalated_ticket() -> None: ...


@given(
    parsers.parse('the ERP is seeded with buyer "{buyer}" and verified contact "{address}"'),
)
def _seeded(buyer: str, address: str) -> None:
    """The world of every scenario here has this buyer. Its contact has an address of its own per
    test: replies are counted per address (`fakes.durable_env`)."""
    assert buyer == BUYER and address.endswith("@nordhavn.example")


# --- a reply over the limit -----------------------------------------------------------------------
@when(parsers.parse('"{name}" releases the reply'))
def _releases(run: Any, console: Console, name: str) -> None:
    assert console.world is not None and console.draft is not None
    # The given step writes only the reason of the hold; these are the replies that explain it.
    run(replies_to(console.env, console.world.durable.address))
    url = path(console.ticket, console.draft, "release")
    response = post(run, console, name, url, {"comment": ""})
    assert response.status_code == 200, response.text
    run_queued_jobs(run, console)


# --- an escalated ticket --------------------------------------------------------------------------
@given(parsers.parse('a buyer asked to change the port of discharge to a port in "{country}"'))
def _sanctioned_port(
    run: Any, console: Console, tmp_path: Path, signing_keys: SigningKeys, country: str
) -> None:
    assert country in SANCTIONS_TEXT

    async def arrive() -> None:
        world = await World.open(
            tmp_path, signing_keys, api=console.env, autonomy_for=lambda _intent: "L1"
        )
        console.world = world
        console.ids = await world.durable.deliver_mail(body=SANCTIONS_TEXT)
        console.ticket = uuid.UUID(console.ids["ticket_id"])
        world.tickets.append(console.ticket)
        world.messages.append(uuid.UUID(console.ids["message_id"]))
        model = SopScriptModel(
            responses=[], classification=classification_for("order_modification"), script=[]
        )
        worker = await world.worker("W1", model=model)
        assert await worker.inbound(console.ids["message_id"]) == "processed"
        console.port = worker.deps.outbound

    run(arrive())


@given(parsers.parse('the ticket is escalated with the priority "{priority}" and a due time'))
def _escalated(run: Any, console: Console, priority: str) -> None:
    ticket = run(ticket_of(console.env, console.ticket))
    assert (ticket["status"], ticket["status_reason"]) == ("escalated", "sanctions_hit")
    assert ticket["primary_intent"] is None  # never classified: code alone made it urgent
    assert ticket["priority"] == priority and priority_rank(priority) >= priority_rank("high")
    assert ticket["sla_due_at"] is not None
    assert console.port.sent == []


@when(parsers.parse('"{name}" takes the ticket, sends a reply and closes the ticket'))
def _finishes(run: Any, console: Console, name: str) -> None:
    sign_in(run, console, name)
    url = f"/v1/tickets/{console.ticket}"
    assert post(run, console, name, f"{url}/takeover", None).status_code == 200
    target = get(run, console, name, f"{url}/reply-target").json()
    body = {
        "reply_id": str(uuid.uuid4()),
        "message_id": target["message_id"],
        "reply_text": OWN,
    }
    response = post(run, console, name, f"{url}/replies", body)
    assert response.status_code == 200, response.text
    run_queued_jobs(run, console)
    response = post(run, console, name, f"{url}/close", {"reason": "other", "text": "Refused."})
    assert response.status_code == 200, response.text
