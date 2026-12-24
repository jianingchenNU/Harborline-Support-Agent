# ruff: noqa: F811, F401
"""M8.9: who "Check the sender again" can never verify. The owner's scenarios are in
17_live_demo.feature."""

from __future__ import annotations

import dataclasses
import uuid
from pathlib import Path
from typing import Any

import pytest

from fakes.contacts import FakeContactLookup, contacts_for
from fakes.eml import FAILING_AUTH_RESULTS, build_eml
from fakes.m7b5_env import add_message, add_ticket
from fakes.m7b6_env import events, query, ticket_of
from fakes.m54b_env import BUYER, Env, SigningKeys
from fakes.m54b_fixtures import env, signing_keys
from fakes.m54c_env import World
from worker.sender import check_again

pytestmark = pytest.mark.integration


class OneMail:
    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    async def get(self, key: str) -> bytes:
        return self.raw


@pytest.mark.parametrize("case", ["another-buyer", "failed-mail-check"])
async def test_the_message_and_the_ticket_stay_as_they_are(
    env: Env, signing_keys: SigningKeys, tmp_path: Path, case: str
) -> None:
    lee = await env.user(["specialist"])
    failed = case == "failed-mail-check"
    ticket = await add_ticket(
        env, status="in_progress", status_reason=None, flags=[], assignee_id=str(lee.id),
        buyer_id=None if failed else BUYER,
    )  # fmt: skip
    message = await add_message(
        env, ticket, sender_verified=False, buyer_id=None, raw_sha256="0" * 64
    )
    world = await World.open(tmp_path, signing_keys, api=env)
    try:
        address = world.durable.address
        mail = build_eml(
            message_id="<m89@nordhavn.example>",
            sender=address,
            auth_results=FAILING_AUTH_RESULTS if failed else None,
        )
        known = contacts_for(address)
        if not failed:
            known[address] = ("C-9", "B-99999", True)
        deps: Any = dataclasses.replace(
            (await world.worker()).deps,
            object_store=OneMail(mail),
            contacts=FakeContactLookup(known),
        )
        before = await ticket_of(env, ticket)
        env.enqueuer.sender_check = lambda m, u: check_again(deps, m, u)
        url = f"/v1/tickets/{ticket}/messages/{message}/sender-check"
        got = await env.call(lee, "POST", url)
        reasons = ["auth_not_aligned"] if failed else ["cross_buyer"]
        assert got.json() == {"checked": True, "can_reply": False, "reasons": reasons}
        assert await ticket_of(env, ticket) == before
        (row,) = await query(
            env, "SELECT sender_verified, buyer_id FROM app.messages WHERE id = :m", m=message
        )
        assert row == {"sender_verified": False, "buyer_id": None}
        (event,) = await events(env, ticket, "sender.checked_again")
        assert event["payload"]["verified"] is False
        other = await env.user(["supervisor"])  # does not have the ticket
        assert (await env.call(other, "POST", url)).json()["error"] == "not_ticket_owner"
    finally:
        await world.close()
