# ruff: noqa: F811, F401
"""M7 gate round 1, second part, through the real graph: two places where a ticket that needs a
person was forgotten.

G1b-1: the exit of a review for a model-side reason (owner ruling 13 of 2026-12-17) stays; when
the SAME run needs a person itself, the ticket goes on `triaged -> human_review` with that run's
reason. G1b-2: a released reply is sent, but does not move a ticket on which an earlier message
still needs a person. G1b-3: so does the agent's own sent reply: the ticket goes to (or stays
in) `human_review` with the reason of the newest such event of another message."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from agent.drafting.models import HANDOFF_REASONS
from fakes.classify_env import classification_response, invalid_json_response
from fakes.fake_chat_model import FakeResponse
from fakes.m7b5_env import add_event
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


def model(classification: FakeResponse | None = None, *, ask: bool = False) -> SopScriptModel:
    """`ask`: nothing is looked up, so the run asks the buyer (a clarifying question)."""
    return SopScriptModel(
        responses=[],
        classification=classification or classification_for("order_status"),
        script=[FINISH] if ask else [call("get_order", ref="NH-4471"), FINISH],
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
        self,
        *answers: dict[str, Any],
        classification: FakeResponse | None = None,
        ask: bool = False,
    ) -> tuple[uuid.UUID, Worker]:
        previous = self.root["rfc_message_id"] if self.root else None
        body = {"body": "Hello,\n\nWhere is our order?\n"} if ask else {}
        ids = await self.world.durable.deliver_mail(in_reply_to=previous, **body)
        if self.root is None:
            self.root = ids
            self.ticket = uuid.UUID(ids["ticket_id"])
            self.world.tickets.append(self.ticket)
        assert ids["ticket_id"] == str(self.ticket)
        message = uuid.UUID(ids["message_id"])
        self.world.messages.append(message)
        run_model = model(classification, ask=ask)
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


# --- G1b-3: the agent's own send -----------------------------------------------------------------
SENT_STATUS = {False: ("resolved", None), True: ("awaiting_customer", "needs_info")}


def at_l1_for_claims(intent: str) -> str:
    """The reply after an approved action is sent; an order status reply is held."""
    return "L1" if intent == "shortage_wrong_item" else "L0"


async def approved_and_resumed(world: World, parked: Any) -> Worker:
    await world.approve(parked.approval_id, "sam")
    worker = await world.worker("R1")
    assert await worker.resume(parked.approval_id) == "processed"
    return worker


def parked_thread(world: World, parked: Any) -> Thread:
    thread = Thread(world)
    thread.root, thread.ticket = parked.ids, parked.ticket_id
    return thread


async def assert_one_reply_sent(thread: Thread, worker: Worker) -> None:
    assert len(worker.deps.outbound.sent) == 1
    sent = await events(thread.world.api, thread.ticket, "reply.sent")
    assert len(sent) == 1
    sql = "SELECT status FROM app.outbound_messages WHERE ticket_id = :t"
    assert await query(thread.world.api, sql, t=thread.ticket) == [{"status": "sent"}]


@pytest.mark.parametrize("handed", HANDOFF_REASONS)
async def test_the_reply_after_an_approval_does_not_resolve_over_another_messages_handoff(
    world: World, handed: str
) -> None:
    world.autonomy_for = at_l1_for_claims
    parked = await world.park()
    thread = parked_thread(world, parked)
    second, held_worker = await thread.mail(handoff(handed))
    assert (await thread.status())[0] == "awaiting_approval"
    (asked,) = await events(world.api, thread.ticket, "ticket.review_requested")
    assert asked["payload"] == {"message_id": str(second), "reason": handed}
    assert held_worker.deps.outbound.sent == []

    worker = await approved_and_resumed(world, parked)
    await assert_one_reply_sent(thread, worker)
    assert len(await world.mcp.credit_notes()) == 1
    assert await thread.status() == ("human_review", handed)
    moves = await thread.moves()
    assert "resolved" not in [m[1] for m in moves]
    assert moves[-1][1:] == ("human_review", handed, "system")
    assert "review_requested" in (await ticket_of(world.api, thread.ticket))["flags"]
    who = await world.api.user(["specialist"])
    assert await thread.in_queue(who, "review")
    assert await thread.in_queue(who, "specialist")


async def test_the_reply_after_an_approval_resolves_when_nothing_else_is_open(
    world: World,
) -> None:
    """Control."""
    world.autonomy_for = at_l1_for_claims
    parked = await world.park()
    thread = parked_thread(world, parked)
    worker = await approved_and_resumed(world, parked)
    await assert_one_reply_sent(thread, worker)
    assert await thread.status() == ("resolved", None)


async def two_model_side_messages(world: World) -> Thread:
    """Message 1 `low_confidence` (never triaged), message 2 `model_unavailable`."""
    thread = await in_model_review(world, "low_confidence")
    second, _ = await thread.mail(classification=FakeResponse(error="unavailable"))
    (asked,) = await events(world.api, thread.ticket, "ticket.review_requested")
    assert asked["payload"] == {"message_id": str(second), "reason": "model_unavailable"}
    assert await thread.status() == ("human_review", "low_confidence")
    world.autonomy_for = lambda _i: "L1"
    return thread


@pytest.mark.parametrize("ask", [False, True], ids=["reply", "clarifying_question"])
async def test_a_reply_sent_by_itself_keeps_the_ticket_another_message_needs_a_person_on(
    world: World, ask: bool
) -> None:
    thread = await two_model_side_messages(world)
    third, worker = await thread.mail(ask=ask)
    assert len(worker.deps.outbound.sent) == 1
    sql = "SELECT kind FROM app.reply_drafts WHERE message_id = :m"
    kind = "clarifying_question" if ask else "reply"
    assert await query(world.api, sql, m=third) == [{"kind": kind}]
    assert await thread.status() == ("human_review", "model_unavailable")
    moves = await thread.moves()
    assert [m[1] for m in moves if m[1] in ("resolved", "awaiting_customer")] == []
    assert moves[-1][1:] == ("human_review", "model_unavailable", "system")
    await assert_one_reply_sent(thread, worker)
    await thread.assert_triaged_once(third)
    who = await world.api.user(["specialist"])
    assert await thread.in_queue(who, "review")


async def test_the_reason_is_that_of_the_newest_event_of_another_message(world: World) -> None:
    thread = await in_model_review(world, "low_confidence")
    await thread.mail(handoff("missing_data"))
    # message 2 was triaged and needs a person itself: the ticket shows its handoff
    assert await thread.status() == ("human_review", "missing_data")
    await thread.mail(handoff("needs_specialist"))
    await thread.mail(classification=FakeResponse(error="unavailable"))
    found = await events(world.api, thread.ticket, "ticket.review_requested")
    assert [e["payload"]["reason"] for e in found][-2:] == [
        "needs_specialist",
        "model_unavailable",
    ]
    # a ticket in review is never resolved: put it back to work, so that the send would resolve it
    world.autonomy_for = lambda _i: "L1"
    await world.api.owner_sql(
        "UPDATE app.tickets SET status = 'in_progress', status_reason = NULL WHERE id = :t",
        t=thread.ticket,
    )
    _, worker = await thread.mail()
    assert len(worker.deps.outbound.sent) == 1
    assert await thread.status() == ("human_review", "model_unavailable")


@pytest.mark.parametrize("ask", [False, True], ids=["reply", "clarifying_question"])
async def test_an_event_older_than_the_last_resolve_does_not_keep_the_ticket(
    world: World, ask: bool
) -> None:
    """Control."""
    thread = await two_model_side_messages(world)
    await add_event(
        world.api,
        thread.ticket,
        "ticket.status_changed",
        {"from": "in_progress", "to": "resolved", "reason": None},
    )
    _, worker = await thread.mail(ask=ask)
    assert len(worker.deps.outbound.sent) == 1
    assert await thread.status() == SENT_STATUS[ask]


async def test_a_clarifying_question_waits_for_the_customer_when_nothing_else_is_open(
    world: World,
) -> None:
    """Control."""
    thread = await in_model_review(world, "low_confidence")
    world.autonomy_for = lambda _i: "L1"
    _, worker = await thread.mail(ask=True)
    assert len(worker.deps.outbound.sent) == 1
    assert await thread.status() == ("awaiting_customer", "needs_info")
