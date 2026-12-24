# ruff: noqa: F811, F401
"""M7.B5: the fields the approval page needed: flags, overdue, names, citations."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from fakes.m7b5_env import add_draft, add_event, add_passage, insert, own_documents
from fakes.m54a_pg import NOW
from fakes.m54b_env import Env, SigningKeys, Spec, create_claim, eur, items_of
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(("seconds", "overdue"), [(-1, False), (0, True)])
async def test_flags_and_overdue_in_the_queue_and_the_detail(
    signing_keys: SigningKeys, seconds: int, overdue: bool
) -> None:
    due = NOW + timedelta(hours=8, seconds=seconds)  # `due_at` of the fixtures is NOW + 8 h
    env = Env(signing_keys, clock=lambda: due)
    try:
        sam = await env.user(["supervisor"])
        flagged = await env.request(flags=["review_requested", "example"])
        rejected = await env.request()
        assert (await env.decide(sam, rejected.id, "reject")).status_code == 200
        items = {
            i["id"]: i
            for status in ("awaiting_approval", "rejected")
            for i in items_of((await env.call(sam, "GET", f"/v1/approvals?status={status}")).json())
        }
        for approval, late, flags in (
            (flagged.id, overdue, ["review_requested", "example"]),
            (rejected.id, False, []),  # nobody waits for it any more
        ):
            one = (await env.call(sam, "GET", f"/v1/approvals/{approval}")).json()
            assert one["overdue"] == items[str(approval)]["overdue"] == late
            assert one["ticket_flags"] == items[str(approval)]["ticket_flags"] == flags
    finally:
        await env.close()


async def test_a_decision_names_the_person(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.refund_2400())
    assert (await env.decide(sam, req.id)).status_code == 200
    (row,) = (await env.call(sam, "GET", f"/v1/approvals/{req.id}")).json()["decisions"]
    assert (row["user_id"], row["user_name"]) == (str(sam.id), "T 54a")


async def test_the_two_steps_of_a_claim_say_what_they_do(env: Env) -> None:
    """M7b.6: step 2 is one only when step 1 of the same message was carried out."""
    sam = await env.user(["supervisor"])
    claim = {**create_claim(), "follow_up": "money"}
    first = await env.request(Spec([claim], [None], [{}], ["supervisor"], "R1"))

    async def effect(approval: uuid.UUID) -> str:
        return (await env.call(sam, "GET", f"/v1/approvals/{approval}")).json()["effect"]

    assert await effect(first.id) == "Step 1 of 2: registers the claim, no money moves."
    second = await env.request(ticket_id=first.ticket_id, message_id=first.message_id, round_=1)
    assert await effect(second.id) == "Issues a credit note of EUR 1,150.00."
    assert (await env.decide(sam, first.id)).status_code == 200
    await insert(
        env, "approval_request_closures", approval_id=first.id, status="consumed",
        reason="all_actions_executed",
    )  # fmt: skip
    assert await effect(second.id) == "Step 2 of 2: issues a credit note of EUR 1,150.00."


async def test_the_draft_has_its_citations(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    chunk = await add_passage(env, f"d-{uuid.uuid4().hex[:8]}", ["Refunds"])
    cited = ["verdict:refund_request", f"kb:{chunk}"]
    await add_draft(env, req.ticket_id, req.message_id, status="ready", citations=cited)
    body = (await env.call(sam, "GET", f"/v1/approvals/{req.id}")).json()
    first, second = body["draft_reply"]["citations"]
    assert first == {"id": cited[0], "kind": "verdict", "kb": None}
    assert (second["kb"]["title"], second["kb"]["section"]) == ("Refunds", [])  # the introduction


async def test_a_claim_is_shown_without_the_addresses_of_its_photos(env: Env) -> None:
    sam = await env.user(["supervisor"])
    claim = create_claim()
    claim["payload"]["evidence_uris"] = ["s3://bucket/secret"]
    req = await env.request(Spec([claim], [None], [{}], ["supervisor"], "R2"))
    resp = await env.call(sam, "GET", f"/v1/approvals/{req.id}")
    assert "s3://" not in resp.text
    assert resp.json()["actions"][0]["payload"]["lines"] == claim["payload"]["lines"]


async def test_the_keys_of_many_requests_are_those_of_each(env: Env) -> None:
    """The queue reads the keys of all requests at once: other requests, earlier revisions and
    invalidated keys must not mix."""
    sam, fred = await env.user(["supervisor"]), await env.user(["finance"])
    untouched = await env.request(Spec.refund_2400())
    first = await env.request(Spec.refund_2400())
    lost = await env.request(Spec.refund_2400())
    edited = await env.request(Spec.refund_2400())
    assert (await env.decide(sam, first.id)).status_code == 200
    assert (await env.decide(fred, lost.id)).status_code == 200
    (key,) = await env.decisions(lost.id)
    gone = {"approval_id": str(lost.id), "decision_id": str(key["id"])}
    await add_event(env, lost.ticket_id, "approval.key_invalidated", gone)
    assert (await env.decide(fred, edited.id)).status_code == 200
    assert (await env.edit(sam, edited, eur("2300.00"))).status_code == 200  # a new revision
    items = {i["id"]: i for i in items_of((await env.call(sam, "GET", "/v1/approvals")).json())}
    given = {r.id: items[str(r.id)]["keys_given"] for r in (untouched, first, lost, edited)}
    assert given == {
        untouched.id: [],
        first.id: ["supervisor"],
        lost.id: [],
        edited.id: ["supervisor"],
    }
