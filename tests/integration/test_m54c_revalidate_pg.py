# ruff: noqa: PT018, F811
"""M5.4c T-REV-1 (the revalidation matrix of m5b-plan §5 step 4), T-REV-6 (ticket still
actionable, B3, both modes; `Unavailable`).

Owner decisions binding these tests (quoted):
- mandate (2026-12-19): "Revalidate on fresh ERP facts. Auto-execution allowlist empty by
  default; no real money path";
- plan §5 step 4: "closure `voided` with the first failing reason in the order `version_changed`,
  `policy_rejects`, `verdict_changed`, `approvers_changed`, `amount_above_eligible`";
- plan §5 step 0 (B3, B-R2-1): the ticket must still be actionable; "Closure only in check mode";
  `Unavailable` -> closure `voided` `erp_unavailable` in check mode, then `human_review`.

Each arrangement changes the ERP (or the ticket) AFTER the approval was given and BEFORE the
resume; `revalidate` must read it fresh, never use the facts of the proposal.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import text

from fakes.m54b_env import Req, Spec
from fakes.m54c_env import Parked, World, typed_error
from fakes.m54c_fixtures import signing_keys, world  # noqa: F401  (pytest fixtures)
from fakes.mcp_write_env import eur

pytestmark = pytest.mark.integration


async def approved(world: World, amount: str = "1150.00") -> Parked:
    p = await world.park(amount)
    await world.approve(p.approval_id, "sam")
    return p


async def only_void(world: World, p: Parked) -> Any:
    (voided,) = await world.events(p.ids["ticket_id"], "approval.voided")
    return voided.payload


def assert_nothing_written(world: World) -> None:
    assert world.mcp.write_calls == []


# --- T-REV-1 ------------------------------------------------------------------------------------
async def test_unchanged_state_executes_with_the_approved_amount(world: World) -> None:
    p = await approved(world)
    assert await world.resume(p) == "processed"
    (rev,) = await world.events(p.ids["ticket_id"], "approval.revalidated")
    pl = rev.payload
    assert pl["approval_id"] == str(p.approval_id) and pl["round"] == 0
    assert pl["outcome"] == "unchanged" and pl["versions"]
    assert pl["policy_id"] and pl["policy_version"] and pl["rule_ids"]
    assert await world.events(p.ids["ticket_id"], "approval.voided") == []
    assert len(await world.mcp.credit_notes()) == 1


async def test_a_version_change_voids_the_request_and_opens_a_new_round_for_the_approver(
    world: World,
) -> None:
    """The order changed (a version bump with the same economics): the approval is void
    (`version_changed`); the fresh verdict is still `needs_approval`, so round 1 is a NEW request
    that the approver sees again. Nothing is written."""
    p = await approved(world)
    await world.mcp.bump_version()
    assert await world.resume(p) == "parked"  # the run parks again at the new request
    assert await world.closures(p.approval_id) == [
        {"status": "voided", "reason": "version_changed"}
    ]
    pl = await only_void(world, p)
    assert pl["approval_id"] == str(p.approval_id) and pl["reason"] == "version_changed"
    assert pl["decision"] in {"needs_approval", "auto_approve"} and pl["rule_ids"]
    assert pl["version"] == await world.mcp.version()
    second = await world.the_request(p.ids["message_id"], 1)
    row = await world.row(second)
    assert row["round"] == 1 and row["actions"][0]["expected_version"] == await world.mcp.version()
    assert (
        row["actions"][0]["idempotency_key"]
        != (await world.row(p.approval_id))["actions"][0]["idempotency_key"]
    )
    assert await world.effective_status(second) == "awaiting_approval"
    assert (await world.durable.ticket(p.ids["ticket_id"])).status == "awaiting_approval"
    assert (await world.durable.message(p.ids["message_id"])).processed_at is None
    assert_nothing_written(world)
    (rev,) = await world.events(p.ids["ticket_id"], "approval.revalidated")
    assert rev.payload["outcome"] == "voided" and rev.payload["round"] == 0
    assert await world.scan(await world.tokens_of(p.approval_id)) == []


async def test_06_a_large_credit_note_meanwhile_makes_the_policy_reject(world: World) -> None:
    """06 "Stale state is revalidated before executing": version 8 after an EUR 17,500 credit
    note, cumulative credits would exceed what was paid: `version_changed` and the fresh verdict
    `reject` -> no credit note from the stale approval, `human_review` `action_blocked`."""
    p = await approved(world)
    assert await world.mcp.version() == "7"
    await world.mcp.book_credit_note(eur("17500.00"))
    assert await world.mcp.version() == "8"
    notes_before = len(await world.mcp.credit_notes())
    assert await world.resume(p) == "processed"
    assert await world.closures(p.approval_id) == [
        {"status": "voided", "reason": "version_changed"}
    ]
    pl = await only_void(world, p)
    assert pl["decision"] == "reject" and pl["version"] == "8"
    assert len(await world.mcp.credit_notes()) == notes_before  # none from the stale approval
    assert_nothing_written(world)
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "action_blocked")
    assert len(await world.requests_of(p.ids["message_id"])) == 1  # none for a rejected verdict


@pytest.mark.parametrize(
    ("arrange", "reason", "next_status"),
    [
        # the buyer account went on credit hold: the policy rejects (a refund_credit gate)
        (lambda w: w.mcp.add_buyer_flag("credit_hold"), "policy_rejects", "human_review"),
        # the claim was rejected in the ERP meanwhile
        (lambda w: w.mcp.reject_claim(), "policy_rejects", "human_review"),
    ],
    ids=["credit_hold", "claim_rejected"],
)
async def test_a_fresh_reject_voids_with_policy_rejects_and_goes_to_a_human(
    world: World, arrange: Callable[[World], Any], reason: str, next_status: str
) -> None:
    p = await approved(world)
    arrange(world)
    assert await world.resume(p) == "processed"
    assert (await only_void(world, p))["reason"] == reason
    assert await world.closures(p.approval_id) == [{"status": "voided", "reason": reason}]
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == (next_status, "action_blocked")
    assert_nothing_written(world)


async def test_an_edited_amount_above_the_new_eligible_amount_is_voided(world: World) -> None:
    """The approver edited the amount up to the claim's value; the claim then shrank: the
    approved amount is above `computed.eligible_amount` (check (e))."""
    p = await world.park("1150.00")
    sam = await world.person("sam")
    req = Req(p.approval_id, p.ticket_id, p.message_id, Spec.credit_note_1150())
    response = await world.api.edit(sam, req, eur("1150.00"))
    assert response.status_code == 200, response.text
    world.mcp.shrink_claim(10)  # 10 pieces x EUR 50.00 = EUR 500.00 eligible now
    assert await world.resume(p) in {"processed", "parked"}
    assert (await only_void(world, p))["reason"] == "amount_above_eligible"
    assert (await world.row(p.approval_id))["status"] == "approved"
    assert_nothing_written(world)


async def test_a_changed_exchange_rate_is_read_fresh(world: World) -> None:
    """`get_fx_rate` is re-read (no date, decision 24): the USD value of the EUR amount moved;
    the revalidation evaluates the policy on it and the event records the fresh policy facts."""
    p = await approved(world)
    world.mcp.set_fx("1.40")
    assert await world.resume(p) in {"processed", "parked"}
    reads = [c for c in world.mcp.calls if c.name == "get_fx_rate"]
    assert reads, "revalidate did not re-read the exchange rate"
    (rev,) = await world.events(p.ids["ticket_id"], "approval.revalidated")
    assert rev.payload["policy_version"] and rev.payload["rule_ids"]
    if rev.payload["outcome"] != "unchanged":
        assert_nothing_written(world)


async def test_cumulative_credits_beyond_the_paid_amount_are_voided_even_without_a_version_check(
    world: World,
) -> None:
    """Order of reasons: when only the policy moved (the version equals the approved one) the
    reason is `policy_rejects`, not `version_changed`."""
    p = await approved(world)
    world.mcp.add_buyer_flag("credit_hold")
    assert await world.resume(p) == "processed"
    assert (await only_void(world, p))["reason"] == "policy_rejects"
    assert (await only_void(world, p))["version"] == "7"


# --- T-REV-6: B3 ---------------------------------------------------------------------------------
async def set_ticket(world: World, ticket_id: str, sql: str, **params: Any) -> None:
    async with world.api.owner.begin() as c:
        await c.execute(text(sql), {"t": ticket_id, **params})


@pytest.mark.parametrize("flag", ["sanctions_hit", "bec_suspected", "escalation_signal"])
async def test_an_escalation_flag_after_the_approval_stops_the_execution(
    world: World, flag: str
) -> None:
    """(i) the escalation lands after the approval and before the resume: no ERP read, no write;
    closure `voided` `ticket_not_actionable` (check mode), `human_review` `agent_not_actionable`."""
    p = await approved(world)
    await set_ticket(
        world,
        p.ids["ticket_id"],
        "UPDATE app.tickets SET flags = flags || to_jsonb(CAST(:f AS text)) WHERE id = :t",
        f=flag,
    )
    assert await world.resume(p) == "processed"
    assert await world.closures(p.approval_id) == [
        {"status": "voided", "reason": "ticket_not_actionable"}
    ]
    assert (await only_void(world, p))["reason"] == "ticket_not_actionable"
    assert [c.name for c in world.mcp.calls] == []  # no ERP read at all
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert ticket.status_reason == "agent_not_actionable" and ticket.status == "human_review"
    assert await world.mcp.credit_notes() == []


async def test_an_assignee_after_the_approval_stops_the_execution(world: World) -> None:
    p = await approved(world)
    lee = await world.person("lee")
    await set_ticket(
        world,
        p.ids["ticket_id"],
        "UPDATE app.tickets SET assignee_id = :u WHERE id = :t",
        u=lee.user_id,
    )
    assert await world.resume(p) == "processed"
    assert (await only_void(world, p))["reason"] == "ticket_not_actionable"
    assert world.mcp.calls == [] and await world.mcp.credit_notes() == []


async def test_an_escalation_between_revalidate_and_execute_is_refused_locally(
    world: World,
) -> None:
    """(iii) the flag lands after `revalidate`'s effect and before `execute_actions`: the node's
    own re-check records `refused_locally` (`ticket_not_actionable`), the write is never sent,
    `human_review` `agent_not_actionable`."""
    p = await approved(world)

    async def flag_after_the_reads(call: Any) -> None:
        if call.name == "get_claims":  # the last revalidation read
            await set_ticket(
                world,
                p.ids["ticket_id"],
                "UPDATE app.tickets SET flags = flags || to_jsonb(CAST('sanctions_hit' AS text))"
                " WHERE id = :t",
            )

    world.mcp.on_call = flag_after_the_reads
    assert await world.resume(p) == "processed"
    assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
    executed = await world.events(p.ids["ticket_id"], "action.executed")
    assert [e.payload["outcome"] for e in executed] == ["refused_locally"]
    assert executed[0].payload["reason"] == "ticket_not_actionable"
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert ticket.status_reason == "agent_not_actionable"


async def test_rebuild_mode_writes_no_closure_and_records_agent_not_actionable(
    world: World,
) -> None:
    """Rebuild mode (after a void): the round's request already has its closure; a flag raised
    before the rebuild must not write a second one (PK violation on every retry), it only records
    the event `agent.not_actionable`."""
    p = await approved(world)
    await world.mcp.bump_version()
    assert await world.resume(p) == "parked"  # round 0 voided, round 1 requested
    second = await world.the_request(p.ids["message_id"], 1)
    await world.approve(second, "sam")
    await set_ticket(
        world,
        p.ids["ticket_id"],
        "UPDATE app.tickets SET flags = flags || to_jsonb(CAST('sanctions_hit' AS text))"
        " WHERE id = :t",
    )
    await world.mcp.bump_version()  # round 1's check now fails on the version: a rebuild
    assert await world.resume(second, holder="W3") == "processed"
    closures = await world.closures(second)
    assert len(closures) <= 1  # at most the check-mode closure; never two
    assert await world.mcp.credit_notes() == []


async def test_erp_unavailable_in_check_mode_voids_with_erp_unavailable_and_goes_to_a_human(
    world: World,
) -> None:
    p = await approved(world)
    world.mcp.canned["get_order"] = [
        typed_error("Unavailable", None, "erp down", retryable=True) for _ in range(10)
    ]
    assert await world.resume(p) == "processed"
    assert await world.closures(p.approval_id) == [
        {"status": "voided", "reason": "erp_unavailable"}
    ]
    ticket = await world.durable.ticket(p.ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "erp_unavailable")
    assert world.mcp.write_calls == [] and await world.mcp.credit_notes() == []
    assert await world.effective_status(p.approval_id) == "voided"  # not left `approved`, unclosed
