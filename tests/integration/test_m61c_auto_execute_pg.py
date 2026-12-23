# ruff: noqa: PT018, F811
"""M6.1c through the real graph (dev Postgres, `fakes.m54c_env.World`): the buyer's real 30-day
auto-approved total is read by code, and the agent's own auto-execute allowlist
(`GraphDeps.auto_execute_actions`, from AGENT_AUTO_EXECUTE_ACTIONS) is the second key of a
token-free money action.

Owner decision 3 (verbatim): "get_auto_approved_total as a read-only commerce-mcp tool, called by
code and never offered to a model: accepted. AGENT_AUTO_EXECUTE_ACTIONS accepted, empty by
default; a test proves it is parsed like MCP_AUTO_EXECUTE_ACTIONS and that with either list empty
no money action executes without an approval."
Ruling: "auto_approved_last_30d ... computed by code from the system's own records of
automatically executed money actions for the buyer in the last 30 days, never from a model and
never from the message. Until then it stays fail-closed."

Interfaces fixed for the implementer:
- the worker reads the total with one `get_auto_approved_total {"currency": <order currency>}`
  call per decision (`sop_decide` and the rebuild of `revalidate`), through the acting buyer's
  `_meta`; a failure of any kind keeps the fail-closed total (verdict `needs_approval`);
- `GraphDeps.auto_execute_actions: frozenset[str]` (default empty; the worker sets it from
  AGENT_AUTO_EXECUTE_ACTIONS): `route_after_risk_gate` goes to `execute_actions` without a
  request only when every decision is `auto` and each action is tier R1 or its type is in that
  set (the gate's `gate_decisions` entry carries `auto_execute: true` then);
- an R2/R3 action executed this way is sent WITHOUT an approval token; commerce-mcp decides
  (its own `MCP_AUTO_EXECUTE_ACTIONS` and the server-side verdict): with its list empty it
  answers `Unauthorized` / `token_required` and nothing is written, and the run does not loop.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import PhotosOnEveryTicket, World, typed_error
from fakes.m54e_env import names_for

pytestmark = pytest.mark.integration

SMALL = "50.00"  # one P-100 piece: EUR 50.00 = USD 54, inside the USD 200 auto band
CREDIT = {"issue_credit_note"}
TOOL = "get_auto_approved_total"


def level(value: str) -> Callable[[str], str]:
    return lambda _intent: value


async def small_claim(world: World) -> tuple[dict[str, Any], Any]:
    return await world.claim_mail(SMALL, intent="damage_claim", photos=2, claim_type="damage")


async def decided(world: World, ticket_id: str) -> list[dict[str, Any]]:
    return [e.payload for e in await world.events(ticket_id, "risk_gate.decided")]


async def open_world(
    tmp_path: Path,
    keys: SigningKeys,
    *,
    autonomy: str | None = "L3",
    agent: set[str] | None = None,
    server: set[str] | None = None,
) -> World:
    return await World.open(
        tmp_path,
        keys,
        autonomy_for=level(autonomy) if autonomy else None,
        agent_auto_execute=agent,
        auto_execute=server or (),
        evidence=PhotosOnEveryTicket(2),
    )


# --- the total is read by code -----------------------------------------------------------------
async def test_the_total_is_read_by_code_with_the_acting_buyer_and_the_order_currency(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    world = await open_world(tmp_path, signing_keys)
    try:
        ids, model = await small_claim(world)
        await (await world.worker("W1", model=model)).inbound(ids["message_id"])
        calls = [c for c in world.mcp.calls if c.name == TOOL]
        assert len(calls) == 1
        assert calls[0].arguments == {"currency": "EUR"}
        assert calls[0].meta["acting_buyer_id"] == world.mcp.wenv.buyer
        assert calls[0].outcome == "ok"
    finally:
        await world.close()


async def test_a_small_claim_at_l3_now_gets_an_auto_approve_verdict_and_an_auto_outcome(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    """With the real total (nothing auto-approved so far) the EUR 50.00 claim is inside the band:
    the verdict is `auto_approve` and the gate's outcome is `auto`; with both allowlists empty the
    run still goes to a request and nothing is written."""
    world = await open_world(tmp_path, signing_keys)
    try:
        p = await world.park(SMALL, intent="damage_claim", photos=2, claim_type="damage")
        events = await decided(world, p.ids["ticket_id"])
        assert [(e["action_type"], e["outcome"], e["reasons"]) for e in events] == [
            ("issue_credit_note", "auto", ["autonomy_band"])
        ]
        assert world.mcp.write_calls == []
        assert (await world.row(p.approval_id))["status"] == "awaiting_approval"
        assert await world.mcp.credit_notes() == []
    finally:
        await world.close()


@pytest.mark.parametrize(
    "failure",
    [
        typed_error("Unavailable", None, retryable=True),
        typed_error("NotFound", None),
        typed_error("Unauthorized", "no_acting_buyer"),
    ],
)
async def test_any_failure_of_the_read_keeps_the_fail_closed_total(
    tmp_path: Path, signing_keys: SigningKeys, failure: Any
) -> None:
    world = await open_world(tmp_path, signing_keys)
    try:
        world.mcp.canned[TOOL] = [failure]
        p = await world.park(SMALL, intent="damage_claim", photos=2, claim_type="damage")
        assert [c.name for c in world.mcp.calls].count(TOOL) == 1  # it was asked for, and failed
        events = await decided(world, p.ids["ticket_id"])
        assert [(e["outcome"], e["reasons"]) for e in events] == [
            ("approval", ["verdict_needs_approval"])
        ]
    finally:
        await world.close()


async def test_a_malformed_answer_keeps_the_fail_closed_total(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    from mcp.types import CallToolResult

    world = await open_world(tmp_path, signing_keys)
    try:
        bad = CallToolResult(
            content=[],
            structured_content={"total": {"amount_minor": "0", "currency": "EUR"}},
            is_error=False,
        )
        world.mcp.canned[TOOL] = [bad]
        p = await world.park(SMALL, intent="damage_claim", photos=2, claim_type="damage")
        assert [c.name for c in world.mcp.calls].count(TOOL) == 1
        events = await decided(world, p.ids["ticket_id"])
        assert [e["reasons"] for e in events] == [["verdict_needs_approval"]]
    finally:
        await world.close()


async def test_a_recorded_auto_approval_shows_in_the_total_the_next_read_returns(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    """The total is the system's own record: the claim the run executed by itself is in it."""
    world = await open_world(tmp_path, signing_keys, agent=CREDIT, server=CREDIT)
    try:
        ids, model = await small_claim(world)
        worker = await world.worker("W1", model=model)
        assert await worker.inbound(ids["message_id"]) == "processed"
        assert len(await world.mcp.credit_notes()) == 1
        total = await world.mcp.wenv.ok(TOOL, {"currency": "EUR"})
        assert total["total"] == {"amount_minor": 5_000, "currency": "EUR"}
    finally:
        await world.close()


async def test_the_rebuild_of_a_claim_first_run_reads_the_total_again(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    world = await open_world(tmp_path, signing_keys, autonomy=None)
    try:
        ids, model = await world.claim_mail("1150.00", with_claim=False)
        w = await world.worker("W1", model=model)
        assert await w.inbound(ids["message_id"]) == "parked"
        first = await world.the_request(ids["message_id"], 0)
        await world.approve(first, *names_for(await world.row(first)))
        assert await world.resume(first) == "parked"
        reads = [c for c in world.mcp.calls if c.name == TOOL]
        assert len(reads) >= 2  # the first decision and the rebuild on fresh facts
    finally:
        await world.close()


# --- with either list empty no money action executes without an approval -----------------------
async def test_both_lists_empty_an_auto_money_outcome_goes_to_request_approval(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    world = await open_world(tmp_path, signing_keys)
    try:
        ids, model = await small_claim(world)
        assert await (await world.worker("W1", model=model)).inbound(ids["message_id"]) == "parked"
        assert [e["outcome"] for e in await decided(world, ids["ticket_id"])] == ["auto"]
        requests = await world.requests_of(ids["message_id"])
        assert [a["action_type"] for r in requests for a in r["actions"]] == ["issue_credit_note"]
        assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
        assert (await world.durable.ticket(ids["ticket_id"])).status == "awaiting_approval"
    finally:
        await world.close()


async def test_the_server_list_alone_does_not_let_the_worker_skip_the_request(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    """MCP_AUTO_EXECUTE_ACTIONS is commerce-mcp's; the worker never reads it."""
    world = await open_world(tmp_path, signing_keys, server=CREDIT)
    try:
        ids, model = await small_claim(world)
        assert await (await world.worker("W1", model=model)).inbound(ids["message_id"]) == "parked"
        assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
        assert len(await world.requests_of(ids["message_id"])) == 1
    finally:
        await world.close()


async def test_the_agent_list_alone_gets_commerce_mcp_s_refusal_and_nothing_is_written(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    world = await open_world(tmp_path, signing_keys, agent=CREDIT)
    try:
        ids, model = await small_claim(world)
        status = await (await world.worker("W1", model=model)).inbound(ids["message_id"])
        assert status in {"processed", "parked"}
        attempts = [c for c in world.mcp.calls if c.name == "issue_credit_note"]
        assert len(attempts) <= 1  # no loop
        for call in attempts:
            assert call.token_sent is False
            assert call.outcome == "Unauthorized" and call.code == "token_required"
        assert await world.mcp.credit_notes() == [] and await world.mcp.refunds() == []
        assert (await world.durable.ticket(ids["ticket_id"])).status in {
            "human_review",
            "awaiting_approval",
        }
    finally:
        await world.close()


async def test_both_lists_with_an_auto_verdict_execute_without_a_request(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    """What 06 "Small in-policy claim" will need."""
    world = await open_world(tmp_path, signing_keys, agent=CREDIT, server=CREDIT)
    try:
        ids, model = await small_claim(world)
        assert await (await world.worker("W1", model=model)).inbound(ids["message_id"]) == (
            "processed"
        )
        assert await world.requests_of(ids["message_id"]) == []  # no approval request at all
        (call,) = [c for c in world.mcp.calls if c.name == "issue_credit_note"]
        assert call.token_sent is False and call.outcome == "ok"
        assert len(await world.mcp.credit_notes()) == 1
        ticket = await world.durable.ticket(ids["ticket_id"])
        assert (ticket.status, ticket.status_reason) == (
            "resolved",
            None,
        )  # M6.3: L3, the reply is sent
        assert len(await world.events(ids["ticket_id"], "action.executed")) == 1
        total = await world.mcp.wenv.ok(TOOL, {"currency": "EUR"})
        assert total["total"]["amount_minor"] == 5_000  # the next decision sees it
    finally:
        await world.close()


async def test_a_second_small_claim_sees_the_first_one_in_the_total(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    world = await open_world(tmp_path, signing_keys, agent=CREDIT, server=CREDIT)
    try:
        ids, model = await small_claim(world)
        await (await world.worker("W1", model=model)).inbound(ids["message_id"])
        ids2, model2 = await small_claim(world)
        await (await world.worker("W2", model=model2)).inbound(ids2["message_id"])
        reads = [c for c in world.mcp.calls if c.name == TOOL]
        assert [c.result["total"]["amount_minor"] for c in reads if c.result][:2] == [0, 5_000]
    finally:
        await world.close()


@pytest.mark.parametrize("autonomy", ["L0", "L1", "L2"])
async def test_the_agent_list_never_lifts_a_gate_outcome_that_is_not_auto(
    tmp_path: Path, signing_keys: SigningKeys, autonomy: str
) -> None:
    world = await open_world(tmp_path, signing_keys, autonomy=autonomy, agent=CREDIT, server=CREDIT)
    try:
        p = await world.park(SMALL, intent="damage_claim", photos=2, claim_type="damage")
        events = await decided(world, p.ids["ticket_id"])
        assert [e["outcome"] for e in events] == ["approval"]
        assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
        assert (await world.row(p.approval_id))["status"] == "awaiting_approval"
    finally:
        await world.close()


async def test_an_action_outside_the_agent_list_still_needs_its_request(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    world = await open_world(
        tmp_path, signing_keys, agent={"issue_refund"}, server=CREDIT | {"issue_refund"}
    )
    try:
        ids, model = await small_claim(world)  # a credit note is proposed, not a refund
        assert await (await world.worker("W1", model=model)).inbound(ids["message_id"]) == "parked"
        assert world.mcp.write_calls == []
        assert [
            a["action_type"]
            for r in await world.requests_of(ids["message_id"])
            for a in r["actions"]
        ] == ["issue_credit_note"]
    finally:
        await world.close()
