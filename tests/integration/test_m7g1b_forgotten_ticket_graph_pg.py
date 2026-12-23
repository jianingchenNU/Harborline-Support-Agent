# ruff: noqa: F811, F401
"""M7 gate round 1, second part, through the real graph: two places where a ticket that needs a
person was forgotten.

G1b-1: the exit of a review for a model-side reason (owner ruling 13 of 2026-12-17) stays; when
the SAME run needs a person itself, the ticket goes on `triaged -> human_review` with that run's
reason. G1b-2: a released reply is sent, but does not move a ticket on which an earlier message
still needs a person."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from agent.drafting.models import HANDOFF_REASONS
from fakes.classify_env import classification_response, invalid_json_response
from fakes.fake_chat_model import FakeResponse
from fakes.m7b6_env import (
    ReleaseWorker,
    answer,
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
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

pytestmark = pytest.mark.integration

MODEL_REASONS = ["low_confidence", "classification_schema_error", "model_unavailable"]
TEXT = "Your order is in production."
PROMISE = "A colleague will follow up with you."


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


def handoff(reason: str) -> dict[str, Any]:
    return draft_payload([paragraph("order_status", f"{TEXT} {PROMISE}")], handoff=reason)


class Thread:
    """One ticket; every `mail` is a mail of the verified buyer, run through the graph."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.root: dict[str, Any] | None = None
        self.ticket = uuid.UUID(int=0)

    async def mail(
        self, *answers: dict[str, Any], classification: FakeResponse | None = None
    ) -> tuple[uuid.UUID, Worker]:
        previous = self.root["rfc_message_id"] if self.root else None
        ids = await self.world.durable.deliver_mail(in_reply_to=previous)
        if self.root is None:
            self.root = ids
            self.ticket = uuid.UUID(ids["ticket_id"])
            self.world.tickets.append(self.ticket)
        assert ids["ticket_id"] == str(self.ticket)
        message = uuid.UUID(ids["message_id"])
        self.world.messages.append(message)
        run_model = model(classification)
        if answers:
            script_drafts(run_model, *answers)
        worker = await self.world.worker(f"W{len(self.world.messages)}", model=run_model)
        assert await worker.inbound(ids["message_id"]) == "processed"
        return message, worker

    async def status(self) -> tuple[str, str | None]:
        row = await ticket_of(self.world.api, self.ticket)
        return row["status"], row["status_reason"]

    async def draft(self, message: uuid.UUID) -> uuid.UUID:
        sql = "SELECT id FROM app.reply_drafts WHERE message_id = :m ORDER BY version"
        return (await query(self.world.api, sql, m=message))[-1]["id"]

    async def in_queue(self, who: User, queue: str) -> bool:
        number = (await ticket_of(self.world.api, self.ticket))["ticket_no"]
        path = f"/v1/tickets?queue={queue}&cursor={number + 1}"
        response = await self.world.api.call(who, "GET", path)
        assert response.status_code == 200, response.text
        return str(self.ticket) in [i["id"] for i in response.json()["items"]]

    async def moves(self) -> list[tuple[str, str, str | None, str]]:
        found = await events(self.world.api, self.ticket, "ticket.status_changed")
        return [
            (e["payload"]["from"], e["payload"]["to"], e["payload"]["reason"], e["actor"])
            for e in found
        ]

    async def assert_triaged_once(self, message: uuid.UUID) -> None:
        (triaged,) = await events(self.world.api, self.ticket, "ticket.triaged")
        assert triaged["payload"]["message_id"] == str(message)
        row = await ticket_of(self.world.api, self.ticket)
        assert row["primary_intent"] == "order_status"
        assert row["priority"] is not None
        assert row["sla_due_at"] is not None


async def in_model_review(world: World, reason: str) -> Thread:
    """Message 1 leaves the ticket in review for a model-side reason, never triaged."""
    answers = {
        "low_confidence": classification_response("other", 0.41),
        "classification_schema_error": invalid_json_response(),
        "model_unavailable": FakeResponse(error="unavailable"),
    }
    thread = Thread(world)
    await thread.mail(classification=answers[reason])
    row = await ticket_of(world.api, thread.ticket)
    assert (row["status"], row["status_reason"]) == ("human_review", reason)
    assert row["primary_intent"] is None
    return thread


# --- G1b-1 ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("reason", MODEL_REASONS)
async def test_a_held_reply_after_the_review_exit_keeps_the_ticket_with_a_person(
    world: World, reason: str
) -> None:
    thread = await in_model_review(world, reason)
    message, _ = await thread.mail()
    assert await thread.status() == ("human_review", "autonomy_review")
    assert (await thread.moves())[-2:] == [
        ("human_review", "triaged", None, "agent"),
        ("triaged", "human_review", "autonomy_review", "system"),
    ]
    await thread.assert_triaged_once(message)
    who = await world.api.user(["specialist"])
    assert await thread.in_queue(who, "review")

    draft = await thread.draft(message)
    held = await shown_held(world.api, who, thread.ticket)
    assert held is not None
    assert held["draft_id"] == str(draft)
    assert held["release_blocked_by"] is None
    assert answer(await release(world.api, who, thread.ticket, draft)) == released(draft)
    job = ReleaseWorker(world.api)
    assert await job.run(draft) == "sent"
    job.later()
    await job.run(draft)
    assert len(job.outbound.sent) == 1
    assert await thread.status() == ("resolved", None)


@pytest.mark.parametrize("handed", HANDOFF_REASONS)
@pytest.mark.parametrize("reason", MODEL_REASONS)
async def test_a_handoff_after_the_review_exit_shows_the_handoff(
    world: World, reason: str, handed: str
) -> None:
    thread = await in_model_review(world, reason)
    message, _ = await thread.mail(handoff(handed))
    assert await thread.status() == ("human_review", handed)
    assert (await thread.moves())[-2:] == [
        ("human_review", "triaged", None, "agent"),
        ("triaged", "human_review", handed, "system"),
    ]
    await thread.assert_triaged_once(message)
    who = await world.api.user(["specialist"])
    assert await thread.in_queue(who, "review")
    assert await thread.in_queue(who, "specialist")
    draft = await thread.draft(message)
    response = await release(world.api, who, thread.ticket, draft)
    assert answer(response) == refused("not_releasable", reason=handed)


@pytest.mark.parametrize("reason", MODEL_REASONS)
async def test_a_handoff_sent_by_itself_after_the_review_exit_is_not_resolved(
    world: World, reason: str
) -> None:
    world.autonomy_for = lambda _i: "L1"
    thread = await in_model_review(world, reason)
    _, worker = await thread.mail(handoff("missing_data"))
    assert len(worker.deps.outbound.sent) == 1
    assert await thread.status() == ("human_review", "missing_data")
    assert "resolved" not in [m[1] for m in await thread.moves()]


@pytest.mark.parametrize("reason", MODEL_REASONS)
async def test_a_reply_sent_by_itself_after_the_review_exit_resolves(
    world: World, reason: str
) -> None:
    """Control: the run needs no person."""
    world.autonomy_for = lambda _i: "L1"
    thread = await in_model_review(world, reason)
    message, worker = await thread.mail()
    assert len(worker.deps.outbound.sent) == 1
    assert await thread.status() == ("resolved", None)
    assert [m[:2] for m in (await thread.moves())[-3:]] == [
        ("human_review", "triaged"),
        ("triaged", "in_progress"),
        ("in_progress", "resolved"),
    ]
    await thread.assert_triaged_once(message)


# --- G1b-2 ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("handed", HANDOFF_REASONS)
async def test_a_released_reply_leaves_a_ticket_an_earlier_message_needs_a_person_on(
    world: World, handed: str
) -> None:
    thread = Thread(world)
    await thread.mail()
    second, _ = await thread.mail(handoff(handed))
    third, _ = await thread.mail()
    before = await thread.status()
    assert before == ("human_review", "autonomy_review")

    who = await world.api.user(["specialist"])
    draft = await thread.draft(third)
    assert answer(await release(world.api, who, thread.ticket, draft)) == released(draft)
    job = ReleaseWorker(world.api)
    assert await job.run(draft) == "sent"
    assert len(job.outbound.sent) == 1
    assert [r["status"] for r in await mail_rows(world.api, draft)] == ["sent"]
    assert await mail_rows(world.api, await thread.draft(second)) == []

    assert await thread.status() == before
    assert await thread.in_queue(who, "review")
    assert await thread.in_queue(who, "specialist")
