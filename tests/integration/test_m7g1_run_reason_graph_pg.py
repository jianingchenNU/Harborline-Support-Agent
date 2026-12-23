# ruff: noqa: F811, F401
"""M7 gate round 1, B1: two buyer messages on one ticket through the real graph at autonomy L0.

Message 1 gives a held reply and the ticket is `human_review` / `autonomy_review`. The run of
message 2 needs a person: the ticket keeps its status and shown reason, the run's reason is
written as `ticket.review_requested`, and the reply of message 2 is not releasable."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from agent.drafting.models import HANDOFF_REASONS
from fakes.m7b6_env import (
    ReleaseWorker,
    answer,
    decisions,
    discard,
    discarded,
    draft_row,
    events,
    mail_rows,
    query,
    refused,
    release,
    released,
    shown_held,
    ticket_of,
)
from fakes.m54b_env import SigningKeys, User
from fakes.m54b_fixtures import signing_keys
from fakes.m54c_env import Worker, World
from fakes.m61_env import draft_payload, paragraph, script_drafts
from fakes.m63_env import order_status_mail
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

pytestmark = pytest.mark.integration

PROMISE = "A colleague will follow up with you."
TEXT = "Your order is in production."


@pytest.fixture
async def world(tmp_path: Path, signing_keys: SigningKeys) -> AsyncIterator[World]:
    w = await World.open(tmp_path, signing_keys, autonomy_for=lambda _i: "L0")
    try:
        yield w
    finally:
        await w.close()


def model() -> SopScriptModel:
    return SopScriptModel(
        responses=[],
        classification=classification_for("order_status"),
        script=[call("get_order", ref="NH-4471"), FINISH],
        extract_facts={},
    )


@dataclass
class Two:
    ticket: uuid.UUID
    first: dict[str, Any]  # the held draft of message 1
    message: uuid.UUID  # message 2
    draft: dict[str, Any]  # the held draft of message 2
    worker: Worker  # of message 2
    who: User


async def drafts_of(world: World, ticket: uuid.UUID) -> list[dict[str, Any]]:
    sql = "SELECT * FROM app.reply_drafts WHERE ticket_id = :t ORDER BY created_at, version"
    return await query(world.api, sql, t=ticket)


async def two_messages(world: World, *answers: dict[str, Any]) -> Two:
    """`answers`: the drafter's answers for message 2 (none: the clean default)."""
    ids, worker = await order_status_mail(world)
    ticket = uuid.UUID(ids["ticket_id"])
    assert await worker.inbound(ids["message_id"]) == "processed"
    (first,) = await drafts_of(world, ticket)
    row = await ticket_of(world.api, ticket)
    assert (row["status"], row["status_reason"]) == ("human_review", "autonomy_review")

    later = await world.durable.deliver_mail(in_reply_to=ids["rfc_message_id"])
    assert later["ticket_id"] == ids["ticket_id"]
    message = uuid.UUID(later["message_id"])
    world.messages.append(message)
    second_model = model()
    if answers:
        script_drafts(second_model, *answers)
    second = await world.worker("W2", model=second_model)
    assert await second.inbound(later["message_id"]) == "processed"
    *_, draft = [d for d in await drafts_of(world, ticket) if d["message_id"] == message]
    assert draft["status"] == "held"
    row = await ticket_of(world.api, ticket)
    assert (row["status"], row["status_reason"]) == ("human_review", "autonomy_review")
    who = await world.api.user(["specialist"])
    return Two(ticket, first, message, draft, second, who)


def handoff(reason: str) -> dict[str, Any]:
    return draft_payload([paragraph("order_status", f"{TEXT} {PROMISE}")], handoff=reason)


async def in_queue(world: World, who: User, ticket: uuid.UUID, queue: str) -> bool:
    number = (await ticket_of(world.api, ticket))["ticket_no"]
    response = await world.api.call(who, "GET", f"/v1/tickets?queue={queue}&cursor={number + 1}")
    assert response.status_code == 200, response.text
    return str(ticket) in [i["id"] for i in response.json()["items"]]


async def review_events(world: World, ticket: uuid.UUID) -> list[tuple[str, dict[str, Any]]]:
    found = await events(world.api, ticket, "ticket.review_requested")
    return [(e["actor"], e["payload"]) for e in found]


@pytest.mark.parametrize("reason", HANDOFF_REASONS)
async def test_the_runs_reason_is_written_on_a_ticket_already_in_review(
    world: World, reason: str
) -> None:
    two = await two_messages(world, handoff(reason))
    assert await review_events(world, two.ticket) == [
        ("system", {"message_id": str(two.message), "reason": reason})
    ]
    assert "review_requested" not in (await ticket_of(world.api, two.ticket))["flags"]


@pytest.mark.parametrize("reason", HANDOFF_REASONS)
async def test_the_reply_of_a_handoff_on_message_two_is_not_released(
    world: World, reason: str
) -> None:
    two = await two_messages(world, handoff(reason))
    draft = two.draft["id"]

    held = await shown_held(world.api, two.who, two.ticket)
    assert held is not None
    assert held["draft_id"] == str(draft)
    assert held["release_blocked_by"] == {"code": "not_releasable", "reason": reason}
    assert held["can_discard"] is True
    response = await release(world.api, two.who, two.ticket, draft)
    assert answer(response) == refused("not_releasable", reason=reason)

    assert await decisions(world.api, draft) == []
    assert draft not in world.api.enqueuer.releases
    assert await mail_rows(world.api, draft) == []
    assert two.worker.deps.outbound.sent == []
    assert (await ticket_of(world.api, two.ticket))["status"] == "human_review"
    assert await in_queue(world, two.who, two.ticket, "specialist")

    assert answer(await discard(world.api, two.who, two.ticket, draft)) == discarded(draft)
    assert (await draft_row(world.api, draft))["status"] == "discarded"
    assert (await ticket_of(world.api, two.ticket))["status"] == "human_review"


async def test_a_guard_failed_run_on_message_two_writes_its_reason_too(world: World) -> None:
    """Not a handoff: follow-up wording without one, twice. The hold reason already forbids the
    release; the run's reason must still be in the trail."""
    wording = draft_payload([paragraph("order_status", f"{TEXT} {PROMISE}")])
    two = await two_messages(world, wording, wording)
    held = await shown_held(world.api, two.who, two.ticket)
    assert held is not None
    assert held["release_blocked_by"] == {"code": "not_releasable", "reason": "guard_failed"}
    assert await review_events(world, two.ticket) == [
        ("system", {"message_id": str(two.message), "reason": "guard_failed"})
    ]


async def test_a_clean_reply_on_message_two_is_released_and_sent_once(world: World) -> None:
    """Control: the run's reason is the ticket's. It is written too (M7.G2) and, being a
    releasable one, blocks nothing."""
    two = await two_messages(world)
    draft = two.draft["id"]
    assert await review_events(world, two.ticket) == [
        ("system", {"message_id": str(two.message), "reason": "autonomy_review"})
    ]
    held = await shown_held(world.api, two.who, two.ticket)
    assert held is not None
    assert held["release_blocked_by"] is None
    assert answer(await release(world.api, two.who, two.ticket, draft)) == released(draft)
    worker = ReleaseWorker(world.api)
    assert await worker.run(draft) == "sent"
    worker.later()
    await worker.run(draft)
    assert len(worker.outbound.sent) == 1
    assert [r["status"] for r in await mail_rows(world.api, draft)] == ["sent"]
