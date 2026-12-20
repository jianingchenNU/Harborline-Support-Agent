# ruff: noqa: E501, PT018, F811, F401
"""M5.4b T-EVT-1 (decision events carry the user id) and T-ENQ-1 (resume enqueue).

Owner ruling 5 (2026-12-18): "tokens prefixed `hlpat_`, never logged, user id on every decision
event." Plan T-EVT-1 (S16): every human-actor event -- `approval.decided`, `approval.approved`,
`approval.rejected`, `approval.taken_over`, `ticket.taken_over`, `approval.approvers_widened`,
`approval.key_invalidated` -- carries `user_id` and actor `user:<uuid>`; `approval.decided` for
`edit` carries `policy_version`; no comment text and no token in any event.
Plan T-ENQ-1: approve/reject/takeover enqueue `resume:<id>`; a failing enqueue still commits the
decision (200, `resume_enqueued: false`).
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

import pytest

from fakes.m54b_env import Env, ResumeRecorder, SigningKeys, Spec, claim_facts, eur
from fakes.m54b_fixtures import env, signing_keys
from policy import evaluate

pytestmark = pytest.mark.integration
HUMAN_EVENTS = (
    "approval.decided",
    "approval.approved",
    "approval.rejected",
    "approval.taken_over",
    "ticket.taken_over",
    "approval.approvers_widened",
    "approval.key_invalidated",
)
COMMENT = "COMMENT-TEXT-SHOULD-STAY-IN-THE-DECISION-ROW"
JWT_SHAPE = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")


def assert_user_event(ev: dict[str, Any], who: Any) -> None:
    assert ev["actor"] == f"user:{who.id}", ev
    assert ev["payload"]["user_id"] == str(who.id), ev


async def test_every_decision_writes_approval_decided_with_the_user_id(env: Env) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    req = await env.request(Spec.refund_2400())
    await env.decide(fei, req.id, comment=COMMENT)
    (ev,) = await env.events(req.ticket_id, "approval.decided")
    assert_user_event(ev, fei)
    p = ev["payload"]
    assert (p["approval_id"], p["decision"], p["role_key"], p["revision"]) == (
        str(req.id),
        "approve",
        "finance",
        1,
    )
    assert p["keys_given"] == ["finance"] and p["keys_missing"] == ["supervisor"]
    await env.decide(sam, req.id, comment=COMMENT)
    decided = await env.events(req.ticket_id, "approval.decided")
    assert_user_event(decided[1], sam)
    assert decided[1]["payload"]["keys_missing"] == [] and set(
        decided[1]["payload"]["keys_given"]
    ) == {"finance", "supervisor"}
    (approved,) = await env.events(req.ticket_id, "approval.approved")
    assert approved["actor"] == sam.actor and approved["payload"]["user_id"] == str(sam.id)


async def test_reject_and_decision_takeover_events_carry_the_user_id(env: Env) -> None:
    sam = await env.user(["supervisor"])
    rejected = await env.request()
    await env.decide(sam, rejected.id, "reject", comment=COMMENT)
    (decided,) = await env.events(rejected.ticket_id, "approval.decided")
    assert_user_event(decided, sam)
    assert decided["payload"]["decision"] == "reject"
    assert decided["payload"]["role_key"] is None
    (ev,) = await env.events(rejected.ticket_id, "approval.rejected")
    assert_user_event(ev, sam)
    taken = await env.request()
    await env.decide(sam, taken.id, "takeover", comment=COMMENT)
    for type_ in ("approval.decided", "approval.taken_over", "ticket.taken_over"):
        (ev,) = await env.events(taken.ticket_id, type_)
        assert_user_event(ev, sam)
    assert ev["payload"].get("approval_id", str(taken.id)) == str(taken.id)


async def test_the_takeover_route_events_carry_the_user_id(env: Env) -> None:
    lee = await env.user(["specialist"])
    req = await env.request()
    await env.takeover(lee, req.ticket_id)
    for type_ in ("ticket.taken_over", "approval.taken_over"):
        (ev,) = await env.events(req.ticket_id, type_)
        assert_user_event(ev, lee)
    (ev,) = await env.events(req.ticket_id, "approval.taken_over")
    assert ev["payload"]["approval_id"] == str(req.id)


async def test_widened_and_invalidated_events_carry_a_user_id(env: Env) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    understated = await env.request(Spec.money(
        claim_facts(eur("2400.00"), claim_type="overpayment"), tool="issue_refund", approvers=["supervisor"]
    ))  # fmt: skip
    await env.decide(sam, understated.id)
    (widened,) = await env.events(understated.ticket_id, "approval.approvers_widened")
    assert_user_event(widened, sam)
    two = await env.request(Spec.refund_2400())
    await env.decide(fei, two.id)
    await env.owner_sql("UPDATE app.users SET active = false WHERE id = :u", u=fei.id)
    await env.decide(sam, two.id)
    (invalid,) = await env.events(two.ticket_id, "approval.key_invalidated")
    assert invalid["actor"].startswith("user:")
    assert invalid["payload"]["user_id"] == str(fei.id)
    uuid.UUID(invalid["payload"]["user_id"])


async def test_an_edit_event_records_the_policy_version_of_its_evaluation(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    await env.edit(sam, req, eur("900.00"), comment=COMMENT)
    decided = [
        e
        for e in await env.events(req.ticket_id, "approval.decided")
        if e["payload"]["decision"] == "edit"
    ]
    (ev,) = decided
    assert_user_event(ev, sam)
    assert (
        ev["policy_version"]
        == evaluate("claims_refunds", claim_facts(eur("900.00"))).policy_version
    )


async def test_no_comment_text_and_no_token_in_any_event(env: Env) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    reqs = [await env.request(Spec.refund_2400()), await env.request(), await env.request()]
    await env.decide(fei, reqs[0].id, comment=COMMENT)
    await env.decide(sam, reqs[0].id, comment=COMMENT)
    await env.edit(sam, reqs[1], eur("900.00"), comment=COMMENT)
    await env.decide(sam, reqs[2].id, "reject", comment=COMMENT)
    for req in reqs:
        blob = json.dumps(await env.events(req.ticket_id), default=str)
        assert COMMENT not in blob and "hlpat_" not in blob and not JWT_SHAPE.search(blob)
        for row in await env.tokens(req.id):
            assert row["token"] not in blob
        decisions = await env.decisions(req.id)
        assert COMMENT in [d["comment"] for d in decisions]  # the comment stays in the decision row


async def test_refused_requests_write_no_approval_event(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    req = await env.request()
    await env.decide(lee, req.id)
    await env.decide(sam, req.id, revision=4)
    await env.edit(sam, req, eur("5000.00"))
    assert [e for e in await env.events(req.ticket_id) if e["type"] in HUMAN_EVENTS] == []
    assert (await env.decide(sam, req.id)).status_code == 200  # the request itself was fine
    assert await env.events(req.ticket_id, "approval.decided")


# --- T-ENQ-1 ---------------------------------------------------------------------------------
async def test_approve_reject_and_takeover_each_enqueue_one_resume(env: Env) -> None:
    sam = await env.user(["supervisor"])
    approved, rejected, taken = await env.request(), await env.request(), await env.request()
    await env.decide(sam, approved.id)
    await env.decide(sam, rejected.id, "reject")
    await env.decide(sam, taken.id, "takeover")
    assert env.enqueuer.resumes == [approved.id, rejected.id, taken.id]


async def test_a_partial_key_enqueues_nothing_and_a_repeat_is_refused(env: Env) -> None:
    fei = await env.user(["finance"])
    req = await env.request(Spec.refund_2400())
    first = await env.decide(fei, req.id)
    assert first.status_code == 200 and first.json()["status"] == "awaiting_approval"
    assert env.enqueuer.resume_attempts == []
    assert (await env.decide(fei, req.id)).status_code == 403  # a repeat by the same user
    assert env.enqueuer.resume_attempts == []


async def test_a_failing_enqueue_still_commits_the_decision(signing_keys: SigningKeys) -> None:
    e = Env(signing_keys, enqueuer=ResumeRecorder(fail_times=1))
    try:
        sam = await e.user(["supervisor"])
        req = await e.request()
        resp = await e.decide(sam, req.id)
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "approved" and resp.json()["resume_enqueued"] is False
        row = await e.row(req.id)
        assert row["status"] == "approved" and row["decided_at"] is not None
        assert len(await e.tokens(req.id)) == 1
        assert e.enqueuer.resume_attempts == [req.id] and e.enqueuer.resumes == []
        (ev,) = await e.events(req.ticket_id, "approval.approved")
        assert ev["actor"] == sam.actor
    finally:
        await e.close()


@pytest.mark.parametrize("decision", ["reject", "takeover"])
async def test_a_failing_enqueue_does_not_undo_a_reject_or_takeover(
    signing_keys: SigningKeys, decision: str
) -> None:
    e = Env(signing_keys, enqueuer=ResumeRecorder(fail_times=5))
    try:
        sam = await e.user(["supervisor"])
        req = await e.request()
        resp = await e.decide(sam, req.id, decision)
        assert resp.status_code == 200 and resp.json()["resume_enqueued"] is False
        assert (await e.row(req.id))["status"] == {"reject": "rejected", "takeover": "taken_over"}[
            decision
        ]
    finally:
        await e.close()
