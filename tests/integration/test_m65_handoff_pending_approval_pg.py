# ruff: noqa: E501, PT018, F811, F401
"""M6.5a defect found by the demo: a handoff never replaces a pending approval (lead ruling
2026-12-22, quoted): "while proposed actions still wait for their approval request, a draft's
handoff does not set the run's review reason and writes no notification or ticket.handoff event
(a person is already asked: the approver); the approval request is created and carries the draft.
The post-execution draft (and a decline after rejection) applies its own handoff as today."

Real graph on `fakes.m54c_env.World` (dev Postgres, approval API, recording commerce-mcp, fake
models). The first drafter answer (the draft the request carries) is scripted per test; a resumed
run has its own model, scripted for the post-execution or decline draft.

(1) claim needing approval + a first draft with a handoff: an `approval_requests` row, the run
    parked at `await_approval`, no reply sent, no handoff notification or event.
(2) approved and executed, final draft without a handoff: reply sent, `resolved`.
(3) the final draft has a handoff: `human_review` / <reason>, ONE notification, ONE event.
(4) rejected, the decline draft has a handoff: the decline is held and the handoff is applied.
(5) an auto-executed `create_claim` whose next money action waits behaves like (1).
(6) a draft the guard holds goes to the approver with its findings and is never sent; a claim with
    a question that ends with `needs_info` still reaches the approver (owner 2026-12-24).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import date
from typing import Any

import pytest
from sqlalchemy import text

from fakes.classify_env import classification_response
from fakes.m52b_claims_env import add_photos, buyer_facts, claim_script, damage_photos
from fakes.m54b_env import Env, SigningKeys
from fakes.m54b_fixtures import signing_keys
from fakes.m54c_env import PhotosOnEveryTicket, World
from fakes.m61_env import DraftContext, commitment, draft_payload, paragraph, script_drafts
from fakes.mcp_write_env import eur

pytestmark = pytest.mark.integration
AUTO = {"create_claim"}  # the money action `issue_credit_note` is not auto-executed here
REASON = "needs_specialist"


@pytest.fixture
async def world(signing_keys: SigningKeys, tmp_path: Any) -> AsyncIterator[World]:
    api = Env(signing_keys)
    w = await World.open(
        tmp_path / "graph",
        signing_keys,
        api=api,
        autonomy_for=lambda i: "L3" if i == "damage_claim" else "L1",
        evidence=PhotosOnEveryTicket(2),
        delivered_on=date(2026, 12, 5),
        version=7,
        paid_minor=eur("18400.00").amount_minor,
        auto_execute=AUTO,
    )
    w.agent_auto_execute = frozenset(AUTO)
    try:
        yield w
    finally:
        await w.close()
        await api.close()


# --- scripted drafter answers ------------------------------------------------------------------------
def pending_draft(handoff: str | None = REASON) -> Any:
    """The draft before the decision: the request is still to be approved."""

    def answer(ctx: DraftContext) -> dict[str, Any]:
        return draft_payload(
            [
                paragraph(s, "Your claim needs an approval before we can credit it.")
                for s in ctx.subtasks or ("damage_claim",)
            ],
            handoff=handoff,
        )

    return answer


def executed_draft(handoff: str | None = None) -> Any:
    def answer(ctx: DraftContext) -> dict[str, Any]:
        import re

        block = ctx.text.split("[executed:", 1)[1] if ctx.executed else ""
        found = re.search(r"amount_minor\W+(\d+)", block)
        minor = int(found.group(1)) if found else None
        shown = f"EUR {minor // 100:,}.{minor % 100:02d}" if minor is not None else "EUR ?"
        return draft_payload(
            [
                paragraph(s, f"We have issued a credit note of {shown} for the damaged goods.")
                for s in ctx.subtasks or ("damage_claim",)
            ],
            commitments=[commitment("credit_note", minor, "EUR")] if minor is not None else [],
            handoff=handoff,
        )

    return answer


def decline_draft(handoff: str | None) -> Any:
    def answer(ctx: DraftContext) -> dict[str, Any]:
        return draft_payload(
            [
                paragraph(s, "We are sorry: we cannot credit this claim on the records we hold.")
                for s in ctx.subtasks or ("damage_claim",)
            ],
            handoff=handoff,
        )

    return answer


async def start(
    world: World, *drafts: Any, with_claim: bool = True, amount: str = "1150.00"
) -> Any:
    ids, model = await world.claim_mail(
        amount, intent="damage_claim", photos=2, claim_type="damage", with_claim=with_claim
    )
    worker = await world.worker("W1", model=model)
    script_drafts(worker.model, *drafts)
    got = await worker.inbound(ids["message_id"])
    return ids, worker, got


async def handoff_effects(world: World, ticket_id: Any) -> tuple[list[dict[str, Any]], list[Any]]:
    async with world.api.owner.connect() as c:
        rows = await c.execute(
            text(
                "SELECT recipient, kind FROM app.notifications WHERE ticket_id = :t AND kind = 'handoff'"
            ),
            {"t": uuid.UUID(str(ticket_id))},
        )
        notes = [dict(r._mapping) for r in rows]
    events = [e for e in await world.events(ticket_id) if e.type == "ticket.handoff"]
    return notes, events


async def outbound(world: World, ticket_id: Any) -> int:
    async with world.api.owner.connect() as c:
        rows = await c.execute(
            text("SELECT id FROM app.outbound_messages WHERE ticket_id = :t"),
            {"t": uuid.UUID(str(ticket_id))},
        )
        return len(list(rows))


async def drafts_of(world: World, ticket_id: Any) -> list[dict[str, Any]]:
    async with world.api.owner.connect() as c:
        rows = await c.execute(
            text(
                "SELECT * FROM app.reply_drafts WHERE ticket_id = :t ORDER BY message_id, version"
            ),
            {"t": uuid.UUID(str(ticket_id))},
        )
        return [dict(r._mapping) for r in rows]


async def assert_parked_untouched(world: World, ids: dict[str, Any], got: str) -> uuid.UUID:
    assert got == "parked", got
    (request,) = await world.requests_of(ids["message_id"])
    approval_id = uuid.UUID(str(request["id"]))
    world.approvals.append(approval_id)
    interrupts = await world.interrupts_of(str(ids["ticket_id"]), str(ids["message_id"]))
    assert [i.value for i in interrupts] == [{"approval_id": str(approval_id)}]
    assert (await world.row(approval_id))["node"] == "await_approval"
    ticket = await world.durable.ticket(str(ids["ticket_id"]))
    assert ticket.status == "awaiting_approval"
    assert await outbound(world, ids["ticket_id"]) == 0, (
        "no reply goes out while the approval waits"
    )
    notes, events = await handoff_effects(world, ids["ticket_id"])
    assert notes == [] and events == [], "a person is already asked: the approver"
    return approval_id


# --- (1) -------------------------------------------------------------------------------------------------
async def test_a_first_draft_with_a_handoff_does_not_replace_the_approval_request(
    world: World,
) -> None:
    ids, _worker, got = await start(world, pending_draft(REASON))
    approval_id = await assert_parked_untouched(world, ids, got)
    state = await world.state_of(str(ids["ticket_id"]), str(ids["message_id"]))
    assert state.get("review_reason") in (None, ""), "the handoff did not set the run's reason"
    (draft,) = await drafts_of(world, ids["ticket_id"])
    assert draft["kind"] == "reply" and draft["status"] == "ready", (
        "the request carries the draft, not held"
    )
    detail = (
        await world.api.call(await world.person("sam"), "GET", f"/v1/approvals/{approval_id}")
    ).json()
    assert detail["draft_reply"] is not None and detail["draft_reply"]["version"] == 1


# --- (2), (3) the final draft ---------------------------------------------------------------------------------
async def approve_and_resume(world: World, approval_id: uuid.UUID, *drafts: Any) -> tuple[str, Any]:
    await world.approve(approval_id, "sam")
    resumer = await world.worker("W2")
    script_drafts(resumer.model, *drafts)
    return await resumer.resume(approval_id), resumer


async def test_approved_and_executed_with_a_final_draft_without_a_handoff_sends_and_resolves(
    world: World,
) -> None:
    ids, _w, got = await start(world, pending_draft(REASON))
    approval_id = await assert_parked_untouched(world, ids, got)
    result, _r = await approve_and_resume(world, approval_id, executed_draft(None))
    assert result == "processed", result
    ticket = await world.durable.ticket(str(ids["ticket_id"]))
    assert ticket.status == "resolved", (ticket.status, ticket.status_reason)
    assert await outbound(world, ids["ticket_id"]) == 1, "the reply of the executed action is sent"
    notes, events = await handoff_effects(world, ids["ticket_id"])
    assert notes == [] and events == [], "the pending draft's handoff was never applied"
    assert [c.name for c in world.mcp.write_calls] == ["create_claim", "issue_credit_note"][
        -len(world.mcp.write_calls) :
    ]


async def test_a_final_draft_with_a_handoff_applies_it_once(world: World) -> None:
    ids, _w, got = await start(world, pending_draft(REASON))
    approval_id = await assert_parked_untouched(world, ids, got)
    result, _r = await approve_and_resume(world, approval_id, executed_draft(REASON))
    assert result == "processed", result
    ticket = await world.durable.ticket(str(ids["ticket_id"]))
    assert (ticket.status, ticket.status_reason) == ("human_review", REASON)
    notes, events = await handoff_effects(world, ids["ticket_id"])
    assert notes == [{"recipient": "pool:specialist", "kind": "handoff"}]
    (event,) = events
    assert event.payload["reason"] == REASON and event.payload["pool"] == "specialist"
    assert [c.name for c in world.mcp.write_calls][-1] == "issue_credit_note"


# --- (4) rejected ------------------------------------------------------------------------------------------------
async def test_a_decline_after_a_rejection_applies_its_own_handoff(world: World) -> None:
    ids, _w, got = await start(world, pending_draft(REASON))
    approval_id = await assert_parked_untouched(world, ids, got)
    resp = await world.api.decide(
        await world.person("sam"),
        approval_id,
        "reject",
        comment="photos show packaging damage only",
    )
    assert resp.status_code == 200, resp.text
    resumer = await world.worker("W2")
    script_drafts(resumer.model, decline_draft(REASON))
    assert await resumer.resume(approval_id) == "processed"
    ticket = await world.durable.ticket(str(ids["ticket_id"]))
    assert ticket.status == "human_review"
    final = [d for d in await drafts_of(world, ids["ticket_id"]) if d["status"] != "superseded"]
    assert [(d["kind"], d["status"]) for d in final] == [("decline", "held")]
    assert await outbound(world, ids["ticket_id"]) == 0
    notes, events = await handoff_effects(world, ids["ticket_id"])
    assert notes == [{"recipient": "pool:specialist", "kind": "handoff"}] and len(events) == 1
    assert [c.name for c in world.mcp.write_calls if c.name == "issue_credit_note"] == []


async def test_a_decline_without_a_handoff_stays_as_before(world: World) -> None:
    ids, _w, got = await start(world, pending_draft(REASON))
    approval_id = await assert_parked_untouched(world, ids, got)
    await world.api.decide(await world.person("sam"), approval_id, "reject", comment="no")
    resumer = await world.worker("W2")
    script_drafts(resumer.model, decline_draft(None))
    assert await resumer.resume(approval_id) == "processed"
    ticket = await world.durable.ticket(str(ids["ticket_id"]))
    assert (ticket.status, ticket.status_reason) == ("human_review", "approval_rejected")
    assert await handoff_effects(world, ids["ticket_id"]) == ([], [])


# --- (5) an auto-executed claim, the next round's money action waits --------------------------------------------
async def test_an_auto_executed_claim_whose_money_action_waits_behaves_like_the_first_case(
    tmp_path: Any, signing_keys: SigningKeys
) -> None:
    """features/06 C-2 (as `test_m61a_claim_rule7_pg`): at L3 `create_claim` runs with no request of
    its own and only the money action waits; the draft the request carries has a handoff."""
    world = await World.open(tmp_path / "c2", signing_keys, autonomy_for=lambda _i: "L3")
    try:
        ids, model = await world.claim_mail("1150.00", with_claim=False)
        worker = await world.worker("W1", model=model)
        script_drafts(worker.model, pending_draft(REASON))
        assert await worker.inbound(ids["message_id"]) == "parked"
        assert [c.name for c in world.mcp.write_calls] == ["create_claim"], (
            "the claim ran by itself"
        )
        requests = await world.requests_of(ids["message_id"])
        (pending,) = [r for r in requests if r["status"] == "awaiting_approval"]
        assert [a["action_type"] for a in pending["actions"]] == ["issue_credit_note"]
        assert await outbound(world, ids["ticket_id"]) == 0
        assert await handoff_effects(world, ids["ticket_id"]) == ([], [])
        ticket = await world.durable.ticket(ids["ticket_id"])
        assert ticket.status == "awaiting_approval"
        state = await world.state_of(str(ids["ticket_id"]), str(ids["message_id"]))
        assert state.get("review_reason") in (None, "")
    finally:
        await world.close()


# --- (6) a held draft and an open question keep no action from its approver (owner 2026-12-24) ---------
async def test_a_held_draft_goes_to_the_approver_with_its_findings_and_is_never_sent(
    world: World,
) -> None:
    wrong = draft_payload(
        [paragraph("damage_claim", "We have issued a credit note of EUR 99.00.")],
        commitments=[commitment("credit_note", 9900, "EUR")],
        handoff=REASON,
    )  # an amount no record holds: the commitments check refuses it, also on the one redraft
    ids, _w, got = await start(world, wrong)
    approval_id = await assert_parked_untouched(world, ids, got)
    sam = await world.person("sam")
    detail = (await world.api.call(sam, "GET", f"/v1/approvals/{approval_id}")).json()
    assert detail["draft_reply"]["status"] == "held"
    assert "amount_mismatch" in {f["check"] for f in detail["draft_reply"]["findings"]}
    # what the model check gets of the claim: the typed lines, as the buyer's statement
    (claimed,) = [
        f["content"]
        for f in (await drafts_of(world, ids["ticket_id"]))[-1]["facts"]
        if f["id"] == "derived:claimed_by_buyer:damage_claim"
    ]
    assert claimed["stated_by"] == "buyer" and claimed["claimed_lines"][0]["qty_affected"] == 23

    result, _r = await approve_and_resume(world, approval_id, executed_draft(None))
    assert result == "processed", result
    assert (await world.durable.ticket(str(ids["ticket_id"]))).status == "resolved"
    drafts = await drafts_of(world, ids["ticket_id"])
    assert "EUR 99.00" not in drafts[-1]["body_text"]
    assert [d["status"] for d in drafts[:-1]] == ["superseded"] * (len(drafts) - 1)
    assert await outbound(world, ids["ticket_id"]) == 1


async def test_a_claim_with_a_question_that_lacks_a_fact_reaches_the_approver(world: World) -> None:
    ids, model = await world.claim_mail(
        "1150.00", intent="damage_claim", photos=2, claim_type="damage"
    )
    model.classification = classification_response(
        "damage_claim", 0.93, secondary=(("shipping_docs_request", 0.8),)
    )
    worker = await world.worker("W1", model=model)
    script_drafts(worker.model, pending_draft(None))
    approval_id = await assert_parked_untouched(world, ids, await worker.inbound(ids["message_id"]))
    state = await world.state_of(str(ids["ticket_id"]), str(ids["message_id"]))
    assert [r["review_reason"] for r in state["sop_results"]] == [None, "needs_info"]

    result, _r = await approve_and_resume(world, approval_id, executed_draft(None))
    assert result == "processed", result
    assert [c.name for c in world.mcp.write_calls][-1] == "issue_credit_note"
    ticket = await world.durable.ticket(str(ids["ticket_id"]))
    # the reply still asks for the missing fact, so the ticket waits for the buyer
    assert (ticket.status, ticket.status_reason) == ("awaiting_customer", "needs_info")
    assert await outbound(world, ids["ticket_id"]) == 1
