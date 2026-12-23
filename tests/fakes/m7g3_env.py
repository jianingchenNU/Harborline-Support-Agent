"""M7 gate round 3: one ticket driven through the real graph, API and release job."""

from __future__ import annotations

import uuid
from typing import Any

from fakes.fake_chat_model import FakeResponse
from fakes.m7b6_env import ReleaseWorker, answer, query, release, released, ticket_of
from fakes.m54b_env import User
from fakes.m54c_env import Worker, World
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

LOOK_UP = [call("get_order", ref="NH-4471"), FINISH]


def order_model(classification: FakeResponse | None = None) -> SopScriptModel:
    return SopScriptModel(
        responses=[],
        classification=classification or classification_for("order_status"),
        script=list(LOOK_UP),
        extract_facts={},
    )


async def mail(
    world: World, root: dict[str, Any] | None
) -> tuple[dict[str, Any], uuid.UUID, Worker]:
    """A mail of the verified buyer (a new ticket without `root`), run through the graph."""
    ids = await world.durable.deliver_mail(in_reply_to=root["rfc_message_id"] if root else None)
    if root is None:
        world.tickets.append(uuid.UUID(ids["ticket_id"]))
    message = uuid.UUID(ids["message_id"])
    world.messages.append(message)
    worker = await world.worker(f"W{len(world.messages)}", model=order_model())
    assert await worker.inbound(ids["message_id"]) == "processed"
    return ids, message, worker


async def state_of(world: World, ticket: uuid.UUID) -> tuple[str, str | None]:
    row = await ticket_of(world.api, ticket)
    return row["status"], row["status_reason"]


async def draft_of(world: World, message: uuid.UUID) -> uuid.UUID:
    sql = "SELECT id FROM app.reply_drafts WHERE message_id = :m ORDER BY version"
    return (await query(world.api, sql, m=message))[-1]["id"]


async def in_queue(world: World, who: User, ticket: uuid.UUID, queue: str) -> bool:
    number = (await ticket_of(world.api, ticket))["ticket_no"]
    path = f"/v1/tickets?queue={queue}&cursor={number + 1}"
    response = await world.api.call(who, "GET", path)
    assert response.status_code == 200, response.text
    return str(ticket) in [i["id"] for i in response.json()["items"]]


async def release_it(world: World, who: User, ticket: uuid.UUID, draft: uuid.UUID) -> None:
    assert answer(await release(world.api, who, ticket, draft)) == released(draft)


async def release_and_send(world: World, who: User, ticket: uuid.UUID, draft: uuid.UUID) -> None:
    await release_it(world, who, ticket, draft)
    job = ReleaseWorker(world.api)
    assert await job.run(draft) == "sent"
    assert len(job.outbound.sent) == 1
