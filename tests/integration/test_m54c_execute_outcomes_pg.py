# ruff: noqa: PT018, E501, F811
"""M5.4c T-EXE-1 (the outcome table of `execute_actions`, m5b-plan §4.4) and the forced-failure
half of T-SEC-4 (no token in lg_checkpoints, effects, events or logs after a failure).

Owner decisions binding these tests (quoted):
- plan §4.4: outcomes are "classified on commerce-mcp's typed `details.code` (S4: never on the
  message text ...) ... An unknown or missing `details.code` is `refused` (fail closed), never a
  new round";
- ruling C: "the approval token is never in a checkpoint";
- research fact (LangGraph 1.3.4): a failed task's exception is stored as `repr(exc)` in
  `checkpoint_writes`, so an exception that carries the token would persist it: the node raises
  `WriteCallFailed(...) from None`, token-free.

commerce-mcp's answers are canned (`mcp.canned`, typed errors as commerce-mcp returns them); a
`None` entry lets the real in-process server answer. Waits for `busy` / `in_progress` are
`GraphDeps.sleep` calls of 2, 4, 8, 16, 16 seconds (the same key and token each time).
"""

from __future__ import annotations

import traceback
from typing import Any

import pytest
from structlog.testing import capture_logs

from fakes.m54c_env import Parked, World, typed_error
from fakes.m54c_fixtures import signing_keys, world  # noqa: F401  (pytest fixtures)

pytestmark = pytest.mark.integration

RETRY_WAITS = [2.0, 4.0, 8.0, 16.0, 16.0]
TOOL = "issue_credit_note"


async def approved(world: World) -> Parked:
    p = await world.park("1150.00")
    await world.approve(p.approval_id, "sam")
    return p


async def run(world: World, p: Parked, *canned: Any) -> tuple[str, Any]:
    world.mcp.canned[TOOL] = list(canned)
    w = await world.worker("W2")
    return await w.resume(p.approval_id), w


async def executed(world: World, p: Parked) -> list[Any]:
    return [e.payload for e in await world.events(p.ids["ticket_id"], "action.executed")]


# --- the outcome table -----------------------------------------------------------------------------
async def test_ok_executes_and_consumes(world: World) -> None:
    p = await approved(world)
    got, _ = await run(world, p)
    assert got == "processed"
    assert [e["outcome"] for e in await executed(world, p)] == ["ok"]
    assert await world.closures(p.approval_id) == [
        {"status": "consumed", "reason": "all_actions_executed"}
    ]


@pytest.mark.parametrize(
    "code",
    ["token_expired", "token_required"],
)
async def test_an_expired_or_missing_token_expires_the_request_and_opens_a_new_round(
    world: World, code: str
) -> None:
    p = await approved(world)
    got, _ = await run(world, p, typed_error("Unauthorized", code, "denied"))
    assert got == "parked"
    (closure,) = await world.closures(p.approval_id)
    assert closure["status"] == "expired"
    (e,) = await executed(world, p)
    assert e["outcome"] == "expired" and e["round"] == 0
    second = await world.the_request(p.ids["message_id"], 1)  # the approver is asked again
    assert await world.effective_status(second) == "awaiting_approval"
    assert await world.mcp.credit_notes() == []


async def test_a_spent_token_voids_with_token_spent_and_is_never_retried(world: World) -> None:
    p = await approved(world)
    got, w = await run(world, p, typed_error("Unauthorized", "token_already_used", "used"))
    assert got == "parked"
    assert await world.closures(p.approval_id) == [{"status": "voided", "reason": "token_spent"}]
    assert [e["outcome"] for e in await executed(world, p)] == ["token_spent"]
    assert len(world.mcp.write_calls) == 1 and w.sleep.delays == []  # no retry with a spent token
    assert (await world.the_request(p.ids["message_id"], 1)) != p.approval_id


async def test_a_version_conflict_voids_with_execution_conflict_and_rebuilds(world: World) -> None:
    p = await approved(world)
    got, _ = await run(
        world, p, typed_error("Conflict", "version_conflict", "changed", current_version="8")
    )
    assert got == "parked"
    assert await world.closures(p.approval_id) == [
        {"status": "voided", "reason": "execution_conflict"}
    ]
    assert [e["outcome"] for e in await executed(world, p)] == ["conflict"]
    assert await world.mcp.credit_notes() == []


async def test_the_outcome_is_classified_on_the_code_never_on_the_message_text(
    world: World,
) -> None:
    """S4: a `version_conflict` whose text says "approval token expired" is a conflict, not an
    expiry; a `token_expired` whose text says "version" is an expiry."""
    p = await approved(world)
    got, _ = await run(
        world, p, typed_error("Conflict", "version_conflict", "approval token expired")
    )
    assert got == "parked"
    assert [e["outcome"] for e in await executed(world, p)] == ["conflict"]
    assert await world.closures(p.approval_id) == [
        {"status": "voided", "reason": "execution_conflict"}
    ]


@pytest.mark.parametrize(
    ("type_", "code", "message"),
    [
        ("Unauthorized", "token_invalid", "invalid approval token"),
        ("Unauthorized", "token_lifetime", "approval token lifetime too long"),
        ("Unauthorized", "scope_mismatch", "approval token scope mismatch"),
        ("Unauthorized", "approvers_not_covered", "approval does not cover required approvers"),
        ("Unauthorized", "distinct_approvers", "approval needs distinct approvers"),
        ("PolicyRejected", None, "policy rejects this refund"),
        ("ValidationError", "idempotency_key_reuse", "key reused"),
        ("ValidationError", None, "bad arguments"),
        ("NotFound", None, "no such order"),
        ("Unauthorized", "some_future_code", "approval token expired"),  # unknown code
        ("Unauthorized", None, "approval token expired"),  # missing code, expiry-looking text
        ("Conflict", None, "version changed"),  # missing code, conflict-looking text
    ],
)
async def test_everything_else_is_refused_and_goes_to_a_human(
    world: World, type_: str, code: str | None, message: str
) -> None:
    p = await approved(world)
    got, _ = await run(world, p, typed_error(type_, code, message))
    assert got == "processed"  # no new round, no new request
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "execution_refused")
    assert [e["outcome"] for e in await executed(world, p)] == ["refused"]
    assert len(world.mcp.write_calls) == 1  # never retried
    assert (
        await world.requests_of(p.ids["message_id"])
        and len(await world.requests_of(p.ids["message_id"])) == 1
    )
    assert await world.mcp.credit_notes() == []


@pytest.mark.parametrize("code", ["busy", "in_progress"])
async def test_a_transient_conflict_is_retried_with_the_same_key_and_token_then_succeeds(
    world: World, code: str
) -> None:
    p = await approved(world)
    busy = typed_error("Conflict", code, "busy", retryable=True)
    got, w = await run(world, p, busy, busy, None)
    assert got == "processed"
    assert w.sleep.delays == RETRY_WAITS[:2]
    assert len(world.mcp.write_calls) == 3
    assert len({c.arguments["idempotency_key"] for c in world.mcp.write_calls}) == 1
    assert [e["outcome"] for e in await executed(world, p)] == ["ok"]
    assert len(await world.mcp.credit_notes()) == 1
    assert len(await world.tokens_of(p.approval_id)) == 1  # the same token each time


@pytest.mark.parametrize("code", ["busy", "in_progress"])
async def test_a_conflict_that_stays_transient_is_unconfirmed(world: World, code: str) -> None:
    p = await approved(world)
    busy = typed_error("Conflict", code, "busy", retryable=True)
    got, w = await run(world, p, *[busy] * 7)
    assert got == "processed"
    assert w.sleep.delays == RETRY_WAITS
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "execution_unconfirmed")
    assert "write_unconfirmed" in ticket.flags
    assert await world.closures(p.approval_id) == [
        {"status": "voided", "reason": "execution_unconfirmed"}
    ]
    assert [e["outcome"] for e in await executed(world, p)] == ["unconfirmed"]
    assert await world.mcp.credit_notes() == []


# --- T-SEC-4: forced failures -----------------------------------------------------------------------
async def test_a_transport_failure_that_carries_the_token_leaves_no_token_behind(
    world: World,
) -> None:
    """The call fails with an exception whose text contains the token (as an HTTP client's error
    can). The node must not let it reach `checkpoint_writes` (stored as `repr(exc)`), the
    effects, the events or the logs; the retry then applies the action once."""
    p = await approved(world)
    (token,) = await world.tokens_of(p.approval_id)
    w = await world.worker("W2")

    async def transport_fails(call: Any) -> None:
        if call.name == TOOL:
            world.mcp.on_call = None
            raise ConnectionError(f"POST /mcp failed, body: approval_token={token}")

    world.mcp.on_call = transport_fails
    raised: BaseException | None = None
    with capture_logs() as logs:
        try:
            await w.resume(p.approval_id)
        except Exception as exc:  # the job may raise (retry) or return; both are acceptable
            raised = exc
    if raised is not None:
        shown = "".join(traceback.format_exception(raised))
        assert token not in shown and token not in repr(raised), "the exception carries the token"
        assert token not in repr(raised.__cause__) and token not in repr(raised.__context__ or "")
    assert await world.scan([token], logs=logs) == []  # checkpoints, effects, events, logs
    assert await world.mcp.credit_notes() == []

    with capture_logs() as logs2:
        assert await (await world.worker("W3")).resume(p.approval_id) == "processed"
    assert len(await world.mcp.credit_notes()) == 1
    assert await world.scan([token], logs=[*logs, *logs2]) == []


async def test_a_typed_error_never_echoes_the_token_into_the_event_or_the_ticket(
    world: World,
) -> None:
    p = await approved(world)
    (token,) = await world.tokens_of(p.approval_id)
    with capture_logs() as logs:
        got, _ = await run(
            world, p, typed_error("Unauthorized", "token_invalid", f"bad token {token}")
        )
    assert got == "processed"
    assert await world.scan([token], logs=logs) == []
