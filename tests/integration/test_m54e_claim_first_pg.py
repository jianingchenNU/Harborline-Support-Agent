# ruff: noqa: PT018, F811
"""M5.4e T-CLM-1 and `version_source` (m5b-plan §4.7 D-CLAIM-1, §5.1, §4.6 follow-up path).

Owner decisions binding these tests (quoted):
- ruling 2 (2026-12-18): "Claims of USD 500 or more: propose what the buyer asked for (a credit
  note when they did not say) ... an approved issue_refund below USD 500 is not refused by
  commerce-mcp because of the default";
- mandate (2026-12-19): "Revalidate on fresh ERP facts ... no real money path";
- plan §4.7: commerce-mcp "evaluates a money action without `claim_id` as `overpayment`, so
  executing it would pay out under the wrong rules": for a claim type other than `overpayment`
  the money action is proposed only when the order has a claim of that type, with its `claim_id`.

Interfaces fixed for the implementer (the plan leaves the field names open):
- the proposed `create_claim` of a run whose money action must wait carries `follow_up ==
  "money"` (a key of the action dict, also in the stored request row's `actions`);
- after `create_claim` executes the run parks again in round 1 (`revalidate` rebuild mode); the
  request of round 1 holds the money action with the new claim's id;
- every proposed action carries `version_source = {"tool": <read tool>, "args": {...}}` of the
  read that produced its version: `get_order` for the order tools AND for `create_claim` (the
  claim is bound to the order), `args` names the order (`ref`).
"""

from __future__ import annotations

import pytest

from fakes.m54c_env import SO, World
from fakes.m54c_fixtures import signing_keys, world  # noqa: F401  (pytest fixtures)
from fakes.m54e_env import MONEY_ACTIONS, money_actions, names_for

pytestmark = pytest.mark.integration


async def claim_of_the_order(world: World) -> dict[str, object]:
    got = await world.mcp.wenv.ok("get_claims", {"so_no": SO})
    (claim,) = got["claims"]
    return claim


async def test_a_new_claim_is_proposed_alone_and_the_money_action_follows_with_its_claim_id(
    world: World,
) -> None:
    ids, model = await world.claim_mail("1150.00", with_claim=False)
    w = await world.worker("W1", model=model)
    assert await w.inbound(ids["message_id"]) == "parked"
    first = await world.the_request(ids["message_id"], 0)
    row = await world.row(first)
    assert [a["action_type"] for a in row["actions"]] == ["create_claim"]  # no money action
    assert row["actions"][0]["follow_up"] == "money"
    assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []

    await world.approve(first, *names_for(row))
    assert await world.resume(first) == "parked"  # round 1: asked again, on the new claim
    assert [c.name for c in world.mcp.write_calls] == ["create_claim"]
    assert await world.mcp.credit_notes() == []  # the claim exists, the money has not moved
    claim = await claim_of_the_order(world)

    second = await world.the_request(ids["message_id"], 1)
    row2 = await world.row(second)
    assert second != first
    assert [a["action_type"] for a in row2["actions"]] == ["issue_credit_note"]
    payload = row2["actions"][0]["payload"]
    assert payload["claim_id"] == claim["claim_id"] and payload["claim_id"]  # never null
    assert payload["so_no"] == SO and payload["reason_code"] == "claim_shortage"
    assert payload["amount"] == {"amount_minor": 115_000, "currency": "EUR"}
    assert row2["actions"][0]["expected_version"] == await world.mcp.version()  # fresh facts
    assert row2["actions"][0].get("follow_up") is None
    assert (await world.state_of(ids["ticket_id"], ids["message_id"]))["approval_round"] == 1

    await world.approve(second, *names_for(row2))
    assert await world.resume(second, holder="W3") == "processed"
    assert [c.name for c in world.mcp.write_calls] == ["create_claim", "issue_credit_note"]
    assert world.mcp.write_calls[1].arguments["claim_id"] == claim["claim_id"]
    assert len(await world.mcp.credit_notes()) == 1
    assert len(await world.events(ids["ticket_id"], "action.executed")) == 2
    assert len(await world.events(ids["ticket_id"], "approval.requested")) == 2


async def test_no_request_and_no_call_ever_carries_a_money_action_without_a_claim_id(
    world: World,
) -> None:
    """Whatever the round, a claim type other than overpayment never reaches commerce-mcp as a
    money action with `claim_id` null (it would be evaluated as an overpayment)."""
    ids, model = await world.claim_mail("1150.00", with_claim=False)
    assert await (await world.worker("W1", model=model)).inbound(ids["message_id"]) == "parked"
    first = await world.the_request(ids["message_id"], 0)
    await world.approve(first, *names_for(await world.row(first)))
    assert await world.resume(first) == "parked"
    second = await world.the_request(ids["message_id"], 1)
    await world.approve(second, *names_for(await world.row(second)))
    assert await world.resume(second, holder="W3") == "processed"
    for request in await world.requests_of(ids["message_id"]):
        for action in money_actions(request):
            assert action["payload"].get("claim_id")
    for call in world.mcp.calls:
        if call.name in MONEY_ACTIONS:
            assert call.arguments.get("claim_id")


async def test_a_claim_that_already_exists_gets_the_money_action_at_once_with_its_id(
    world: World,
) -> None:
    ids, model = await world.claim_mail("1150.00")
    claim = await claim_of_the_order(world)
    assert await (await world.worker("W1", model=model)).inbound(ids["message_id"]) == "parked"
    row = await world.row(await world.the_request(ids["message_id"], 0))
    assert [a["action_type"] for a in row["actions"]] == ["issue_credit_note"]
    assert row["actions"][0]["payload"]["claim_id"] == claim["claim_id"]
    assert "follow_up" not in row["actions"][0] or row["actions"][0]["follow_up"] is None


# --- version_source ---------------------------------------------------------------------------
@pytest.mark.parametrize("with_claim", [True, False])
async def test_every_proposed_action_records_the_read_that_produced_its_version(
    world: World, with_claim: bool
) -> None:
    ids, model = await world.claim_mail("1150.00", with_claim=with_claim)
    assert await (await world.worker("W1", model=model)).inbound(ids["message_id"]) == "parked"
    row = await world.row(await world.the_request(ids["message_id"], 0))
    assert row["actions"]
    for action in row["actions"]:
        source = action["version_source"]
        assert set(source) == {"tool", "args"}
        assert source["tool"] == "get_order"
        assert source["args"]["ref"] in {SO, "NH-4471"}  # the order, as the gather read it
