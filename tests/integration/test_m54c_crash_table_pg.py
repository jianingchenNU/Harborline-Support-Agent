# ruff: noqa: PT018, E501, F811
"""M5.4c: the crash-point table of m5b-plan §4.4 / §4.5 (C0-C8, C7b). For EVERY point at which
the worker (or commerce-mcp) can die around an approved write, the action applies EXACTLY ONCE
after the retry and every effect appears once: one ERP write, one `action.executed`, one
`approval.revalidated` per round, one closure, `processed_at` set once, no token anywhere in
lg_checkpoints, effects, events or logs.

Owner decisions binding these tests (quoted):
- ruling B: "fenced lease; exactly-once node effects (app.graph_node_effects)";
- mandate (2026-12-19): "exactly-once execution after resume ... no token in checkpoints or logs";
- ruling C: "the approval token is never in a checkpoint (resume value carries only the approval
  id)";
- plan §4.5 "Crash-safety": a node's effect rows commit with its writes; the checkpoint is a
  separate commit; a retry reads the stored effect and does not repeat the write.

The table (how each row is arranged here; every retry runs on a NEW worker with new deps):
- C0 the worker dies after `revalidate`'s effect, before anything of `execute_actions`
  (checkpoint armed on the 2nd checkpoint write after the resume);
- C1 dies before sending the write (`crash_before_call`);
- C2 commerce-mcp died after `begin_write`, before the ERP call: inside the 30 s window the node
  waits and ends `unconfirmed` (human review, nothing written); after the window the replayed
  token is `token_already_used` -> `token_spent` -> void -> a new round, approved again;
- C3 ERP committed, commerce-mcp died before `complete_write`: the same call answers from the
  ledger;
- C4 commerce-mcp answered ok and the worker died before recording the effect (also with the
  token purged: the stored result is not needed, the ledger answers);
- C5 effect committed, the superstep checkpoint fails;
- C6 the closure INSERT fails (a temporary trigger of the owner role): retried, no second write;
- C7 the run parked and is resumed (no crash: the baseline);
- C7b the first checkpoint write after the resume fails;
- C8 dies during `revalidate`'s reads (`get_order`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from sqlalchemy import text
from structlog.testing import capture_logs

from fakes.m54c_env import CRASH, Parked, SimulatedCrash, World
from fakes.m54c_fixtures import signing_keys, world  # noqa: F401  (pytest fixtures)

pytestmark = pytest.mark.integration


async def approved(world: World, amount: str = "1150.00") -> Parked:
    p = await world.park(amount)
    await world.approve(p.approval_id, "sam")
    return p


async def crash_then_recover(
    world: World, p: Parked, arrange: Callable[[Any], Awaitable[None] | None]
) -> list[str]:
    """Run the resume job on W2 with the fault `arrange(worker)` armed (it must fire), then on
    fresh workers until the job answers; returns the job results of the attempts."""
    w = await world.worker("W2")
    result = arrange(w)
    if result is not None:
        await result
    with pytest.raises(CRASH):
        await w.resume(p.approval_id)
    results: list[str] = []
    for n in range(3, 6):
        results.append(await (await world.worker(f"W{n}")).resume(p.approval_id))
        if results[-1] == "processed":
            break
    return results


async def assert_applied_exactly_once(world: World, p: Parked, *, logs: Any = ()) -> None:
    ticket_id, message_id = p.ids["ticket_id"], p.ids["message_id"]
    assert [c["amount"]["amount_minor"] for c in await world.mcp.credit_notes()] == [115_000]
    assert len(await world.events(ticket_id, "action.executed")) == 1
    assert len(await world.events(ticket_id, "approval.revalidated")) == 1
    assert len(await world.events(ticket_id, "approval.requested")) == 1
    assert await world.closures(p.approval_id) == [
        {"status": "consumed", "reason": "all_actions_executed"}
    ]
    assert (await world.durable.message(message_id)).processed_at is not None
    assert await world.durable.lease_is_free(ticket_id)
    effects = await world.durable.effects(message_id)
    assert len(effects) == len(set(effects))
    ticket = await world.durable.ticket(ticket_id)
    assert (ticket.status, ticket.status_reason) == (
        "human_review",
        "autonomy_review",
    )  # M6.3: L0, the reply is held for review
    assert await world.resume(p, holder="W9") == "closed"  # a late duplicate job does nothing
    assert len(await world.mcp.credit_notes()) == 1
    assert await world.scan(await world.tokens_of(p.approval_id), logs=logs) == []


async def test_c7_parked_then_resumed_applies_once(world: World) -> None:
    p = await approved(world)
    with capture_logs() as logs:
        assert await world.resume(p) == "processed"
    await assert_applied_exactly_once(world, p, logs=logs)


async def test_c0_dies_after_revalidate_before_execute(world: World) -> None:
    """Document: the next checkpoint write after `revalidate`'s effect fails (2nd after the
    resume: the first is the one that closes the interrupt). Nothing was written; the retry
    reads the stored revalidate effect (no second `approval.revalidated`) and executes once."""
    p = await approved(world)
    w = await world.worker("W2")
    w.saver.arm(2)
    with pytest.raises(CRASH):
        await w.resume(p.approval_id)
    assert w.saver.failures == 1
    assert world.mcp.write_calls == []
    assert await (await world.worker("W3")).resume(p.approval_id) == "processed"
    await assert_applied_exactly_once(world, p)


async def test_c1_dies_before_sending_the_write(world: World) -> None:
    p = await approved(world)
    world.mcp.crash_before_call("issue_credit_note")
    results = await crash_then_recover(world, p, lambda w: None)
    assert results[-1] == "processed"
    assert [c.outcome for c in world.mcp.write_calls] == ["worker_died_before_sending", "ok"]
    await assert_applied_exactly_once(world, p)


async def test_c3_erp_committed_but_the_server_died_before_complete_write(world: World) -> None:
    p = await approved(world)
    world.mcp.fail_after_erp_commit("create_credit_note")
    results = await crash_then_recover(world, p, lambda w: None)
    assert results[-1] == "processed"
    assert len(world.mcp.write_calls) == 2  # the retry reached the server with the same key
    keys = {c.arguments["idempotency_key"] for c in world.mcp.write_calls}
    assert len(keys) == 1  # the same key: the ledger answered
    await assert_applied_exactly_once(world, p)


@pytest.mark.parametrize("purge_token", [False, True])
async def test_c4_the_answer_was_ok_but_the_worker_died_before_recording_it(
    world: World, purge_token: bool
) -> None:
    p = await approved(world)
    world.mcp.crash_after_ok = True
    w = await world.worker("W2")
    with pytest.raises(CRASH):
        await w.resume(p.approval_id)
    assert len(await world.mcp.credit_notes()) == 1  # applied before the death
    if purge_token:  # the token is gone (expired and cleaned up): the retry needs no token
        async with world.api.owner.begin() as c:
            await c.execute(
                text("DELETE FROM app.approval_tokens WHERE approval_id = :i"),
                {"i": p.approval_id},
            )
    assert await (await world.worker("W3")).resume(p.approval_id) == "processed"
    await assert_applied_exactly_once(world, p)


async def test_c5_the_effect_committed_but_the_checkpoint_failed(world: World) -> None:
    p = await approved(world)
    w = await world.worker("W2")

    async def at_the_write(call: Any) -> None:
        if call.name == "issue_credit_note":
            w.saver.arm(1)  # the superstep checkpoint after the node

    world.mcp.on_call = at_the_write
    with pytest.raises(CRASH):
        await w.resume(p.approval_id)
    assert w.saver.failures == 1 and len(await world.mcp.credit_notes()) == 1
    assert await world.durable.effects(p.ids["message_id"])  # the effect row is committed
    assert await (await world.worker("W3")).resume(p.approval_id) == "processed"
    assert len(world.mcp.write_calls) == 1  # the retry did NOT call commerce-mcp again
    await assert_applied_exactly_once(world, p)


async def test_c6_the_closure_insert_fails_and_the_retry_does_not_write_again(
    world: World,
) -> None:
    p = await approved(world)
    ident = str(p.approval_id).replace("-", "_")
    async with world.api.owner.begin() as c:
        await c.execute(
            text(
                f"CREATE FUNCTION app.m54c_fail_{ident}() RETURNS trigger LANGUAGE plpgsql AS $$"
                f" BEGIN IF NEW.approval_id = '{p.approval_id}' THEN"
                " RAISE EXCEPTION 'm54c: closure insert refused'; END IF; RETURN NEW; END $$"
            )
        )
        await c.execute(
            text(
                f"CREATE TRIGGER m54c_fail_{ident} BEFORE INSERT ON app.approval_request_closures"
                f" FOR EACH ROW EXECUTE FUNCTION app.m54c_fail_{ident}()"
            )
        )
    try:
        w = await world.worker("W2")
        with pytest.raises(Exception, match="closure insert refused") as raised:
            await w.resume(p.approval_id)
        assert not isinstance(raised.value, SimulatedCrash)
        assert len(await world.mcp.credit_notes()) == 1  # the write itself had been done
    finally:
        async with world.api.owner.begin() as c:
            await c.execute(
                text(f"DROP TRIGGER IF EXISTS m54c_fail_{ident} ON app.approval_request_closures")
            )
            await c.execute(text(f"DROP FUNCTION IF EXISTS app.m54c_fail_{ident}()"))
    assert await (await world.worker("W3")).resume(p.approval_id) == "processed"
    assert len(world.mcp.write_calls) == 1
    await assert_applied_exactly_once(world, p)


async def test_c7b_the_first_checkpoint_write_after_the_resume_fails(world: World) -> None:
    p = await approved(world)
    w = await world.worker("W2")
    w.saver.arm(1)
    with pytest.raises(CRASH):
        await w.resume(p.approval_id)
    assert w.saver.failures == 1
    assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
    # the stored resume value (not a second one) drives the retry: a duplicate job is harmless
    first = await (await world.worker("W3")).resume(p.approval_id)
    assert first == "processed"
    await assert_applied_exactly_once(world, p)


async def test_c8_dies_during_the_revalidation_reads(world: World) -> None:
    p = await approved(world)
    world.mcp.crash_before_call("get_order", nth=2)  # nth=1 was the SOP read before the park
    results = await crash_then_recover(world, p, lambda w: None)
    assert results[-1] == "processed"
    await assert_applied_exactly_once(world, p)


# --- C2: commerce-mcp died after begin_write, before the ERP call ----------------------------------
async def test_c2_inside_the_window_the_outcome_is_unconfirmed_and_nothing_is_written(
    world: World,
) -> None:
    p = await approved(world)
    world.mcp.fail_after_begin_write = True
    w = await world.worker("W2")  # the sleep does not advance the clock: still inside 30 s
    with pytest.raises(CRASH):
        await w.resume(p.approval_id)
    world.mcp.fail_after_begin_write = False
    w3 = await world.worker("W3")
    assert await w3.resume(p.approval_id) == "processed"
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "execution_unconfirmed")
    assert "write_unconfirmed" in ticket.flags
    assert await world.mcp.credit_notes() == []
    assert w3.sleep.delays == [2.0, 4.0, 8.0, 16.0, 16.0]  # the `in_progress` waits, same key+token
    assert await world.closures(p.approval_id) == [
        {"status": "voided", "reason": "execution_unconfirmed"}
    ]
    assert len({c.arguments["idempotency_key"] for c in world.mcp.write_calls}) == 1
    assert await world.scan(await world.tokens_of(p.approval_id)) == []


async def test_c2_after_the_window_the_spent_token_voids_the_request_and_a_new_round_executes_once(
    world: World,
) -> None:
    p = await approved(world)
    first_tokens = await world.tokens_of(p.approval_id)  # keep: the row may go once spent
    assert len(first_tokens) == 1
    world.mcp.fail_after_begin_write = True
    w = await world.worker("W2")
    with pytest.raises(CRASH):
        await w.resume(p.approval_id)
    world.mcp.fail_after_begin_write = False
    world.mcp.clock.advance(31)  # past the pending window: the attempt never landed
    # spent token -> void -> rebuild -> a new round: the run parks again (plan 4.4)
    assert await (await world.worker("W3")).resume(p.approval_id) == "parked"
    assert await world.closures(p.approval_id) == [{"status": "voided", "reason": "token_spent"}]
    assert await world.mcp.credit_notes() == []  # the spent token is never retried

    second = await world.the_request(p.ids["message_id"], 1)  # uuid5(:1): rebuilt and parked again
    assert second != p.approval_id
    assert await world.effective_status(second) == "awaiting_approval"
    assert (await world.durable.ticket(p.ids["ticket_id"])).status == "awaiting_approval"
    await world.approve(second, "sam")
    assert await world.resume(second, holder="W4") == "processed"
    notes = await world.mcp.credit_notes()
    assert [c["amount"]["amount_minor"] for c in notes] == [115_000]
    first_key = (await world.row(p.approval_id))["actions"][0]["idempotency_key"]
    second_key = (await world.row(second))["actions"][0]["idempotency_key"]
    assert first_key != second_key  # a round has its own key (T-KEY-1)
    outcomes = [
        e.payload["outcome"] for e in await world.events(p.ids["ticket_id"], "action.executed")
    ]
    assert outcomes == ["token_spent", "ok"]  # the spent attempt is recorded; applied once
    assert await world.closures(second) == [
        {"status": "consumed", "reason": "all_actions_executed"}
    ]
    tokens = [*first_tokens, *await world.tokens_of(second)]
    assert len(set(tokens)) == 2 and await world.scan(tokens) == []
