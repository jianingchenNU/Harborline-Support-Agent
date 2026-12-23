# ruff: noqa: F811, F401
"""M7.B6: can a graph run reach a draft that a person has decided?

`draft_reply` marks the earlier drafts of its message `superseded`; `hold_draft` sets `held`.
A decision needs a `draft.held` event, which the run of that message writes after the draft, so
the tests below run the real graph after a decision: the job again, the message unprocessed again
(a redelivery after a crash) and a later message of the buyer. The last tests force the two
writes to happen anyway and pin what they may not undo."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.deps import run_config
from agent.nodes.draft_reply import draft_reply
from agent.nodes.send_gate import hold_draft
from agent.runs.lease import acquire
from fakes.m7b5_env import decide, held_ticket
from fakes.m7b6_env import decisions, draft_row, events, query, release
from fakes.m54b_env import Env, SigningKeys
from fakes.m54b_fixtures import env, signing_keys
from fakes.m54c_env import World
from fakes.m63_env import order_status_mail
from fakes.sop_env import FINISH, SopScriptModel, call, classification_for

pytestmark = pytest.mark.integration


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


async def drafts_of(world: World, ticket: Any) -> list[dict[str, Any]]:
    sql = "SELECT * FROM app.reply_drafts WHERE ticket_id = :t ORDER BY created_at, version"
    return await query(world.api, sql, t=ticket)


async def decided(world: World, decision: str) -> tuple[dict[str, Any], uuid.UUID, Any, Any]:
    """A mail run to its held draft, then decided: (ids, ticket, draft, worker)."""
    ids, worker = await order_status_mail(world)
    ticket = uuid.UUID(ids["ticket_id"])
    assert await worker.inbound(ids["message_id"]) == "processed"
    (draft,) = await drafts_of(world, ticket)
    assert draft["status"] == "held"
    who = await world.api.user(["specialist"])
    await decide(world.api, who, ticket, draft["id"], decision, 4)
    status = "released" if decision == "release" else "discarded"
    await world.api.owner_sql(
        "UPDATE app.reply_drafts SET status = :s WHERE id = :d", s=status, d=draft["id"]
    )
    return ids, ticket, {**draft, "status": status}, worker


async def assert_untouched(world: World, ticket: Any, draft: Any, outbound: Any) -> None:
    assert (await draft_row(world.api, draft["id"]))["status"] == draft["status"]
    held = [
        e
        for e in await events(world.api, ticket, "draft.held")
        if e["payload"]["draft_id"] == str(draft["id"])
    ]
    assert len(held) == 1
    assert outbound.sent == []


@pytest.mark.parametrize("decision", ["release", "discard"])
async def test_the_job_of_a_processed_message_reaches_nothing(world: World, decision: str) -> None:
    ids, ticket, draft, worker = await decided(world, decision)
    assert await worker.inbound(ids["message_id"]) == "already_processed"
    await assert_untouched(world, ticket, draft, worker.deps.outbound)


@pytest.mark.parametrize("decision", ["release", "discard"])
async def test_a_redelivery_replays_the_recorded_effects(world: World, decision: str) -> None:
    """A crash after the last node and before `processed_at`."""
    ids, ticket, draft, _ = await decided(world, decision)
    await world.api.owner_sql(
        "UPDATE app.messages SET processed_at = NULL WHERE id = :m", m=uuid.UUID(ids["message_id"])
    )
    again = await world.worker("W2", model=model())
    await again.inbound(ids["message_id"])
    assert len(await drafts_of(world, ticket)) == 1
    await assert_untouched(world, ticket, draft, again.deps.outbound)


@pytest.mark.parametrize("decision", ["release", "discard"])
async def test_a_later_message_does_not_touch_the_decided_draft(
    world: World, decision: str
) -> None:
    ids, ticket, draft, _ = await decided(world, decision)
    later = await world.durable.deliver_mail(in_reply_to=ids["rfc_message_id"])
    assert later["ticket_id"] == ids["ticket_id"]
    world.messages.append(uuid.UUID(later["message_id"]))
    worker = await world.worker("W2", model=model())
    await worker.inbound(later["message_id"])
    await assert_untouched(world, ticket, draft, worker.deps.outbound)


@pytest.mark.parametrize("decision", ["release", "discard"])
async def test_a_draft_reply_forced_to_run_again_keeps_the_decision(
    world: World, decision: str
) -> None:
    """Forced: the graph never does this. The node is called again on the run's own state, with
    its recorded effect gone, so it writes its new version and supersedes the earlier ones."""
    ids, ticket, draft, worker = await decided(world, decision)
    message = uuid.UUID(ids["message_id"])
    lease = await acquire(
        world.durable.factory,
        ticket_id=ticket,
        message_id=message,
        holder="forced",
        now=datetime.now(UTC),
        duration=timedelta(minutes=5),
    )
    assert lease is not None
    config = run_config(worker.deps, lease)
    state = (await worker.pipeline.graph.aget_state(config)).values
    await world.api.owner_sql("DELETE FROM app.graph_node_effects WHERE message_id = :m", m=message)
    again = await world.worker("W2", model=model())
    await draft_reply(state, run_config(again.deps, lease))
    assert len(await drafts_of(world, ticket)) == 2, "draft_reply did not write"
    assert (await draft_row(world.api, draft["id"]))["status"] == draft["status"]


async def test_after_a_real_human_request_the_held_reply_is_not_released(world: World) -> None:
    ids, worker = await order_status_mail(world)
    ticket = uuid.UUID(ids["ticket_id"])
    assert await worker.inbound(ids["message_id"]) == "processed"
    (draft,) = await drafts_of(world, ticket)
    later = await world.durable.deliver_mail(body="HUMAN\n", in_reply_to=ids["rfc_message_id"])
    world.messages.append(uuid.UUID(later["message_id"]))
    second = await world.worker("W2")  # no model: HUMAN is read by code
    await second.inbound(later["message_id"])
    who = await world.api.user(["specialist"])
    response = await release(world.api, who, ticket, draft["id"])
    assert response.status_code == 409, response.text
    assert await decisions(world.api, draft["id"]) == []


@pytest.mark.parametrize("status", ["discarded", "released"])
async def test_hold_draft_never_overwrites_a_discard(env: Env, status: str) -> None:
    """A released draft IS held again (the job does that); a discarded one stays discarded."""
    ticket, _, draft = await held_ticket(env)
    await env.owner_sql("UPDATE app.reply_drafts SET status = :s WHERE id = :d", s=status, d=draft)
    async with async_sessionmaker(env.owner)() as session, session.begin():
        held = {"draft_id": str(draft), "status": status}
        await hold_draft(session, ticket, held, "unverified_sender")
    wanted = "discarded" if status == "discarded" else "held"
    assert (await draft_row(env, draft))["status"] == wanted
