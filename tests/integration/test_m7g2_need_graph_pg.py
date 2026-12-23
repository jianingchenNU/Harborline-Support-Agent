# ruff: noqa: F811, F401
"""M7 gate round 2 through the real graph, API and release job: the reviewer's variants A and B
(the reason that BROUGHT the ticket into review), S1 (a graph-sent reply over another message's
held one) and the same model reason twice."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from fakes.fake_chat_model import FakeResponse
from fakes.m7b5_env import decide
from fakes.m7b6_env import (
    ReleaseWorker,
    answer,
    events,
    mail_rows,
    query,
    release,
    released,
    ticket_of,
)
from fakes.m54b_env import SigningKeys, User
from fakes.m54b_fixtures import signing_keys
from fakes.m54c_env import Parked, Worker, World
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(tmp_path: Path, signing_keys: SigningKeys) -> AsyncIterator[World]:
    w = await World.open(tmp_path, signing_keys, autonomy_for=lambda _i: "L0")
    try:
        yield w
    finally:
        await w.close()


def model(classification: FakeResponse | None = None) -> SopScriptModel:
    return SopScriptModel(
        responses=[],
        classification=classification or classification_for("order_status"),
        script=[call("get_order", ref="NH-4471"), FINISH],
        extract_facts={},
    )


async def mail(
    world: World,
    root: dict[str, Any] | None,
    classification: FakeResponse | None = None,
) -> tuple[dict[str, Any], uuid.UUID, Worker]:
    """A mail of the verified buyer (a new ticket without `root`), run through the graph."""
    ids = await world.durable.deliver_mail(in_reply_to=root["rfc_message_id"] if root else None)
    if root is None:
        world.tickets.append(uuid.UUID(ids["ticket_id"]))
    message = uuid.UUID(ids["message_id"])
    world.messages.append(message)
    worker = await world.worker(f"W{len(world.messages)}", model=model(classification))
    assert await worker.inbound(ids["message_id"]) == "processed"
    return ids, message, worker


async def state_of(world: World, ticket: uuid.UUID) -> tuple[str, str | None]:
    row = await ticket_of(world.api, ticket)
    return row["status"], row["status_reason"]


async def draft_of(world: World, message: uuid.UUID) -> uuid.UUID:
    sql = "SELECT id FROM app.reply_drafts WHERE message_id = :m ORDER BY version"
    return (await query(world.api, sql, m=message))[-1]["id"]


async def in_review_queue(world: World, who: User, ticket: uuid.UUID) -> bool:
    number = (await ticket_of(world.api, ticket))["ticket_no"]
    path = f"/v1/tickets?queue=review&cursor={number + 1}"
    response = await world.api.call(who, "GET", path)
    assert response.status_code == 200, response.text
    return str(ticket) in [i["id"] for i in response.json()["items"]]


async def release_and_send(world: World, who: User, ticket: uuid.UUID, draft: uuid.UUID) -> None:
    assert answer(await release(world.api, who, ticket, draft)) == released(draft)
    job = ReleaseWorker(world.api)
    assert await job.run(draft) == "sent"
    job.later()
    await job.run(draft)
    assert len(job.outbound.sent) == 1
    assert [r["status"] for r in await mail_rows(world.api, draft)] == ["sent"]


# --- 1. variants A and B -------------------------------------------------------------------------
async def claim_blocked(world: World, parked: Parked) -> str:
    """A: approved, the order changes before the execution, `revalidate` blocks. No decline."""
    await world.approve(parked.approval_id, "sam")
    world.mcp.reject_claim()
    assert await world.resume(parked) == "processed"
    assert await world.mcp.credit_notes() == []
    return "action_blocked"


async def claim_rejected(world: World, parked: Parked) -> str:
    """B: rejected, the drafted decline is held."""
    sam = await world.person("sam")
    response = await world.api.decide(sam, parked.approval_id, "reject", comment="not eligible")
    assert response.status_code == 200, response.text
    assert await world.resume(parked) == "processed"
    sql = "SELECT kind, status FROM app.reply_drafts WHERE id = :d"
    (decline,) = await query(world.api, sql, d=await draft_of(world, parked.message_id))
    assert decline == {"kind": "decline", "status": "held"}
    return "approval_rejected"


@pytest.mark.parametrize("variant", [claim_blocked, claim_rejected])
async def test_a_released_reply_does_not_resolve_over_the_reason_that_brought_the_ticket(
    world: World, variant: Any
) -> None:
    parked = await world.park()
    ticket = parked.ticket_id
    reason = await variant(world, parked)
    assert await state_of(world, ticket) == ("human_review", reason)
    _, second, _ = await mail(world, parked.ids)
    assert await state_of(world, ticket) == ("human_review", reason)

    who = await world.api.user(["specialist"])
    await release_and_send(world, who, ticket, await draft_of(world, second))
    assert await state_of(world, ticket) == ("human_review", reason)
    assert await in_review_queue(world, who, ticket)


# --- 2. S1 ---------------------------------------------------------------------------------------
def at_l1_for_claims(intent: str) -> str:
    return "L1" if intent == "shortage_wrong_item" else "L0"


async def pending_and_a_held_reply(world: World) -> tuple[Parked, uuid.UUID]:
    world.autonomy_for = at_l1_for_claims
    parked = await world.park()
    _, second, _ = await mail(world, parked.ids)
    assert (await state_of(world, parked.ticket_id))[0] == "awaiting_approval"
    sql = "SELECT status FROM app.reply_drafts WHERE id = :d"
    assert await query(world.api, sql, d=await draft_of(world, second)) == [{"status": "held"}]
    return parked, second


async def approve_and_send(world: World, parked: Parked) -> None:
    await world.approve(parked.approval_id, "sam")
    worker = await world.worker("R1")
    assert await worker.resume(parked.approval_id) == "processed"
    assert len(worker.deps.outbound.sent) == 1


async def test_a_graph_sent_reply_does_not_resolve_over_a_held_one(world: World) -> None:
    parked, _ = await pending_and_a_held_reply(world)
    ticket = parked.ticket_id
    await approve_and_send(world, parked)
    assert await state_of(world, ticket) == ("human_review", "autonomy_review")
    who = await world.api.user(["specialist"])
    assert await in_review_queue(world, who, ticket)


async def test_a_discarded_reply_of_another_message_does_not_keep_the_ticket(
    world: World,
) -> None:
    """Control. The API discards only on a ticket in review: the rows are written directly."""
    parked, second = await pending_and_a_held_reply(world)
    draft = await draft_of(world, second)
    who = await world.api.user(["specialist"])
    await world.api.owner_sql(
        "UPDATE app.reply_drafts SET status = 'discarded' WHERE id = :d", d=draft
    )
    later = 10**6  # `decide` counts minutes from a fixed base: far after the hold
    await decide(world.api, who, parked.ticket_id, draft, "discard", later)
    await approve_and_send(world, parked)
    assert await state_of(world, parked.ticket_id) == ("resolved", None)


# --- 3. the same reason twice --------------------------------------------------------------------
async def test_the_same_model_reason_twice_stays_with_a_person(world: World) -> None:
    outage = FakeResponse(error="unavailable")
    ids, first, _ = await mail(world, None, outage)
    ticket = uuid.UUID(ids["ticket_id"])
    _, second, _ = await mail(world, ids, outage)
    assert await state_of(world, ticket) == ("human_review", "model_unavailable")
    moved = [
        e["payload"]
        for e in await events(world.api, ticket, "ticket.status_changed")
        if e["payload"]["to"] == "human_review"
    ]
    assert [p.get("message_id") for p in moved] == [str(first)]
    found = await events(world.api, ticket, "ticket.review_requested")
    assert [e["payload"] for e in found] == [
        {"message_id": str(second), "reason": "model_unavailable"}
    ]

    world.autonomy_for = lambda _i: "L1"
    _, _, worker = await mail(world, ids)
    assert len(worker.deps.outbound.sent) == 1
    assert await state_of(world, ticket) == ("human_review", "model_unavailable")
    back = (await events(world.api, ticket, "ticket.status_changed"))[-1]["payload"]
    assert (back["from"], back["to"]) == ("triaged", "human_review")
    who = await world.api.user(["specialist"])
    assert await in_review_queue(world, who, ticket)


async def test_one_model_reason_alone_still_ends_with_the_reply(world: World) -> None:
    """Control: ruling 13."""
    ids, _, _ = await mail(world, None, FakeResponse(error="unavailable"))
    ticket = uuid.UUID(ids["ticket_id"])
    world.autonomy_for = lambda _i: "L1"
    _, _, worker = await mail(world, ids)
    assert len(worker.deps.outbound.sent) == 1
    assert await state_of(world, ticket) == ("resolved", None)
