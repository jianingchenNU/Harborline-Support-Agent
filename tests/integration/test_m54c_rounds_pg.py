# ruff: noqa: PT018, F811
"""M5.4c T-RES-7 (rounds, B1, m5b-plan §4.6): a state change after an approval voids it and asks
the approver again; at most three rounds per message run (0, 1, 2); the increment lives in
`revalidate`'s recorded effect only; every round has its own idempotency key, so a round never
applies twice (T-KEY-1) and the whole run applies the action once.

Owner decisions binding these tests (quoted):
- ruling B: "fenced lease; exactly-once node effects (app.graph_node_effects)";
- mandate (2026-12-19): "exactly-once execution after resume ... Revalidate on fresh ERP facts";
- plan §4.6: "a `revalidate` whose increment would give 3 writes no proposals, appends
  `approval.rounds_exceeded` and routes to `human_review` reason `approval_rounds_exceeded`".
"""

from __future__ import annotations

import pytest

from fakes.m54c_env import CRASH, World
from fakes.m54c_fixtures import signing_keys, world  # noqa: F401  (pytest fixtures)

pytestmark = pytest.mark.integration


async def test_a_version_change_before_the_resume_gives_a_second_request_and_one_credit_note(
    world: World,
) -> None:
    p = await world.park()
    await world.approve(p.approval_id, "sam")
    await world.mcp.bump_version()
    assert await world.resume(p) == "parked"
    second = await world.the_request(p.ids["message_id"], 1)
    assert second != p.approval_id and await world.mcp.credit_notes() == []
    version_before_the_write = await world.mcp.version()  # the credit note itself bumps it
    await world.approve(second, "sam")
    assert await world.resume(second, holder="W3") == "processed"
    assert len(await world.mcp.credit_notes()) == 1
    (write,) = world.mcp.write_calls
    assert write.arguments["expected_version"] == version_before_the_write
    assert (
        write.arguments["idempotency_key"]
        == (await world.row(second))["actions"][0]["idempotency_key"]
    )
    assert len(await world.events(p.ids["ticket_id"], "approval.requested")) == 2
    assert len(await world.events(p.ids["ticket_id"], "approval.revalidated")) == 2
    assert len(await world.events(p.ids["ticket_id"], "action.executed")) == 1
    state = await world.state_of(p.ids["ticket_id"], p.ids["message_id"])
    assert state["approval_round"] == 1  # incremented once, in revalidate's effect
    effects = await world.durable.effects(p.ids["message_id"])
    assert len(effects) == len(set(effects))
    assert {("request_approval", 0), ("request_approval", 1)} <= set(effects)
    assert ("revalidate", 0) in effects and ("revalidate", 10) in effects  # round * 10 + mode
    assert (
        await world.scan([*await world.tokens_of(p.approval_id), *await world.tokens_of(second)])
        == []
    )


async def test_a_replayed_revalidate_returns_the_stored_round_and_does_not_increment_again(
    world: World,
) -> None:
    p = await world.park()
    await world.approve(p.approval_id, "sam")
    await world.mcp.bump_version()
    w = await world.worker("W2")
    w.saver.arm(2)  # dies after `revalidate`'s effect (round 0 -> 1), before its checkpoint
    with pytest.raises(CRASH):
        await w.resume(p.approval_id)
    assert w.saver.failures == 1
    assert await (await world.worker("W3")).resume(p.approval_id) == "parked"
    assert len(await world.requests_of(p.ids["message_id"])) == 2  # not three
    state = await world.state_of(p.ids["ticket_id"], p.ids["message_id"])
    assert state["approval_round"] == 1
    assert len(await world.events(p.ids["ticket_id"], "approval.voided")) == 1


async def test_a_third_change_ends_in_approval_rounds_exceeded(world: World) -> None:
    p = await world.park()
    current = p.approval_id
    for round_ in (0, 1):  # two voids give rounds 1 and 2
        await world.approve(current, "sam")
        await world.mcp.bump_version()
        assert await world.resume(current, holder=f"W{round_ + 2}") == "parked"
        current = await world.the_request(p.ids["message_id"], round_ + 1)
    await world.approve(current, "sam")
    await world.mcp.bump_version()  # the third change: its increment would give round 3
    assert await world.resume(current, holder="W9") == "processed"
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "approval_rounds_exceeded")
    assert len(await world.events(p.ids["ticket_id"], "approval.rounds_exceeded")) == 1
    assert len(await world.requests_of(p.ids["message_id"])) == 3  # no round 3
    assert await world.mcp.credit_notes() == [] and world.mcp.write_calls == []
    assert await world.closures(current) == [{"status": "voided", "reason": "version_changed"}]
    assert (await world.durable.message(p.ids["message_id"])).processed_at is not None
