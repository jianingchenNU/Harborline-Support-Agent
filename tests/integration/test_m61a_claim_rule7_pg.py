# ruff: noqa: F811, PT018
"""M6.1a (C-2) through the real graph (dev Postgres, `fakes.m54c_env.World`).

Owner ruling 2026-12-20: "at L3 a new claim is created without a request and only the money
action waits, which is what features/06 'Refund above the auto band waits for supervisor
approval' says. Below the band (L0, L1) create_claim still needs its own approval; two approvals
in sequence are accepted there."

A shortage claim of EUR 1150.00 on an order with no claim: the SOP proposes `create_claim` first
(follow_up money, D-CLAIM-1). At L3 the gate answers `auto` for it (R1, in the band): the run goes
to `execute_actions` (R1 auto path), the claim is created through commerce-mcp WITHOUT any
approval request or token, the SOP revalidates and the run parks ONLY for the money action. At L1
the first request holds `create_claim` itself and nothing is written before it is approved.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import SO, World
from fakes.m54e_env import MONEY_ACTIONS, names_for

pytestmark = pytest.mark.integration


def level(value: str) -> Callable[[str], str]:
    return lambda _intent: value


async def test_at_l3_a_new_claim_is_created_without_a_request_and_only_the_money_action_waits(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    world = await World.open(tmp_path, signing_keys, autonomy_for=level("L3"))
    try:
        ids, model = await world.claim_mail("1150.00", with_claim=False)
        w = await world.worker("W1", model=model)
        assert await w.inbound(ids["message_id"]) == "parked"

        # the claim was written by the run itself, with no approval of its own
        assert [c.name for c in world.mcp.write_calls] == ["create_claim"]
        assert await world.mcp.credit_notes() == [] and await world.mcp.refunds() == []
        gate_events = [e.payload for e in await world.events(ids["ticket_id"], "risk_gate.decided")]
        by_action = {e["action_type"]: e for e in gate_events}
        assert by_action["create_claim"]["outcome"] == "auto"
        assert by_action["create_claim"]["reasons"] == ["autonomy_band"]
        assert by_action[next(a for a in MONEY_ACTIONS if a in by_action)]["outcome"] == "approval"

        # every request of the message holds the money action only: no request for the claim
        requests = await world.requests_of(ids["message_id"])
        assert requests, "the run must park on the money action"
        for request in requests:
            assert [a["action_type"] for a in request["actions"]] == ["issue_credit_note"]
        (pending,) = [r for r in requests if r["status"] == "awaiting_approval"]
        action = pending["actions"][0]
        claim = (await world.mcp.wenv.ok("get_claims", {"so_no": SO}))["claims"][0]
        assert action["payload"]["claim_id"] == claim["claim_id"]  # the claim the run just made
        assert (await world.durable.ticket(ids["ticket_id"])).status == "awaiting_approval"

        # the money action then needs its approval and is executed once approved
        await world.approve(pending["id"], *names_for(pending))
        assert await world.resume(pending["id"], holder="W3") == "processed"
        assert [c.name for c in world.mcp.write_calls] == ["create_claim", "issue_credit_note"]
        assert len(await world.mcp.credit_notes()) == 1
        executed = await world.events(ids["ticket_id"], "action.executed")
        assert len(executed) == 2
        assert len(await world.events(ids["ticket_id"], "approval.requested")) == 1
    finally:
        await world.close()


async def test_at_l1_the_new_claim_still_parks_for_its_own_approval_first(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    world = await World.open(tmp_path, signing_keys, autonomy_for=level("L1"))
    try:
        ids, model = await world.claim_mail("1150.00", with_claim=False)
        w = await world.worker("W1", model=model)
        assert await w.inbound(ids["message_id"]) == "parked"
        first = await world.the_request(ids["message_id"], 0)
        row = await world.row(first)
        assert [a["action_type"] for a in row["actions"]] == ["create_claim"]
        assert world.mcp.write_calls == []  # nothing is written before the approval
        gate_events = await world.events(ids["ticket_id"], "risk_gate.decided")
        (claim_event,) = [
            e.payload for e in gate_events if e.payload["action_type"] == "create_claim"
        ]
        assert claim_event["outcome"] == "approval"
        assert claim_event["reasons"] == ["verdict_needs_approval", "below_autonomy_band"]

        await world.approve(first, *names_for(row))
        assert await world.resume(first) == "parked"  # two approvals in sequence are accepted
        assert [c.name for c in world.mcp.write_calls] == ["create_claim"]
        second = await world.the_request(ids["message_id"], 1)
        assert [a["action_type"] for a in (await world.row(second))["actions"]] == [
            "issue_credit_note"
        ]
    finally:
        await world.close()
