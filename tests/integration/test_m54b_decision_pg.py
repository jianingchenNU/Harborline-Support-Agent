# ruff: noqa: PT018, F811, F401
"""M5.4b T-API-1 (check order of the decision route), T-API-2 (two distinct keys), T-API-5
(approvers recomputed, widen only), T-API-6 (key givers re-checked at the last key).

The API runs in-process on the dev Postgres as `app_api` (what compose `api` runs as, owner
ruling R6); rows are committed by the owner under unique ids (`fakes.m54b_env`).

Owner decisions binding these tests (quoted):
- ruling 5 (2026-12-18): "tokens prefixed `hlpat_`, never logged, user id on every decision event".
- mandate (2026-12-19): "never unauthenticated; above USD 2,000 two distinct users. Signing key
  readable by the API only; worker/agent can neither mint nor approve".
- plan §3.3: "two distinct users whenever two roles are required"; check order auth →
  requester/taker → role → exists → status → revision → actionable (409 ticket_not_actionable) →
  keys → edit.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest

from fakes.m54b_env import (
    Env,
    Spec,
    claim_facts,
    eur,
    items_of,
    usd,
)
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration


def error_of(resp: httpx.Response, status: int, code: str) -> None:
    assert resp.status_code == status, resp.text
    assert resp.json()["error"] == code, resp.text


# --- T-API-1: check order --------------------------------------------------------------------
async def test_every_route_is_401_without_a_token_even_for_unknown_ids(env: Env) -> None:
    unknown = uuid.uuid4()
    for method, path in (
        ("GET", "/v1/approvals?status=awaiting_approval&role=finance"),
        ("GET", f"/v1/approvals/{unknown}"),
        ("POST", f"/v1/approvals/{unknown}/decision"),
        ("POST", f"/v1/tickets/{unknown}/takeover"),
    ):
        resp = await env.call(None, method, path, {})
        assert resp.status_code == 401, (method, path, resp.text)
        assert resp.json() == {"error": "unauthenticated"}


async def test_check_2_a_specialist_who_took_over_is_the_requester_not_a_role_failure(
    env: Env,
) -> None:
    """06 "Requester cannot approve their own request": lee (specialist) took over; the 403 is
    `requester_cannot_approve`, not `role_not_permitted`, and the request being `taken_over`
    does not mask it (check 2 precedes the role and status checks)."""
    lee = await env.user(["specialist"])
    req = await env.request()
    assert (await env.takeover(lee, req.ticket_id)).status_code == 200
    assert (await env.row(req.id))["status"] == "taken_over"
    error_of(await env.decide(lee, req.id), 403, "requester_cannot_approve")


async def test_check_2_a_supervisor_who_took_over_is_still_the_requester(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    assert (await env.takeover(sam, req.ticket_id)).status_code == 200
    for decision in ("approve", "reject"):
        error_of(await env.decide(sam, req.id, decision), 403, "requester_cannot_approve")


async def test_check_2_the_first_taker_stays_barred_after_a_second_takeover(env: Env) -> None:
    """S5a: every taker, not only the latest; also for a later request of the same ticket."""
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    first = await env.request()
    assert (await env.takeover(lee, first.ticket_id)).status_code == 200
    assert (await env.takeover(sam, first.ticket_id)).status_code == 200
    assert (await env.ticket_row(first.ticket_id))["assignee_id"] == str(sam.id)
    later = await env.request(ticket_id=first.ticket_id)
    for req in (first, later):
        error_of(await env.decide(lee, req.id), 403, "requester_cannot_approve")


async def test_check_2_a_user_who_never_took_over_is_not_barred(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    req = await env.request()
    assert (await env.takeover(lee, req.ticket_id)).status_code == 200
    other = await env.request()  # another ticket: lee never took it over
    assert (await env.decide(sam, other.id)).status_code == 200


async def test_check_3_role_precedes_existence_and_leaks_nothing(env: Env) -> None:
    lee = await env.user(["specialist"])
    comp = await env.user(["compliance"])
    req = await env.request()
    for who in (lee, comp):
        error_of(await env.decide(who, req.id), 403, "role_not_permitted")
        error_of(await env.decide(who, uuid.uuid4()), 403, "role_not_permitted")  # unknown id


async def test_check_4_unknown_request_is_404_for_an_approver(env: Env) -> None:
    sam = await env.user(["supervisor"])
    error_of(await env.decide(sam, uuid.uuid4()), 404, "not_found")


async def test_check_5_a_decided_request_is_409_not_pending(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    assert (await env.decide(sam, req.id, "reject")).status_code == 200
    resp = await env.decide(sam, req.id)
    error_of(resp, 409, "not_pending")
    assert (await env.row(req.id))["status"] == "rejected"


async def test_check_6_stale_revision_is_409_and_precedes_the_later_checks(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    error_of(await env.decide(sam, req.id, revision=2), 409, "stale_revision")
    # not_pending (5) wins over stale_revision (6)
    assert (await env.decide(sam, req.id, "reject")).status_code == 200
    error_of(await env.decide(sam, req.id, revision=9), 409, "not_pending")


@pytest.mark.parametrize(
    "arrange",
    [
        {"ticket_status": "escalated"},
        {"assignee": str(uuid.uuid4())},
        {"flags": ["sanctions_hit"]},
        {"flags": ["bec_suspected"]},
        {"flags": ["escalation_signal"]},
    ],
    ids=["escalated", "assigned", "sanctions_hit", "bec_suspected", "escalation_signal"],
)
@pytest.mark.parametrize("decision", ["approve", "edit", "reject"])
async def test_check_7_a_ticket_the_agent_may_not_act_on_is_409(
    env: Env, arrange: dict[str, Any], decision: str
) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request(**arrange)
    if decision == "edit":
        resp = await env.edit(sam, req, eur("900.00"))
    else:
        resp = await env.decide(sam, req.id, decision)
    error_of(resp, 409, "ticket_not_actionable")
    row = await env.row(req.id)
    assert (row["status"], row["revision"]) == ("awaiting_approval", 1)
    assert await env.decisions(req.id) == []
    assert env.enqueuer.resumes == []


async def test_check_7_a_flag_that_is_not_in_the_list_does_not_block(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request(flags=["unverified_reply"])
    assert (await env.decide(sam, req.id)).status_code == 200


async def test_check_7_precedes_the_key_checks_and_follows_the_revision_check(env: Env) -> None:
    sam = await env.user(["supervisor"])
    fei_only = await env.request(
        Spec.money(claim_facts(eur("1150.00")), approvers=["finance"]), ticket_status="escalated"
    )
    error_of(await env.decide(sam, fei_only.id), 409, "ticket_not_actionable")  # not no_missing_key
    stale = await env.request(ticket_status="escalated")
    error_of(await env.decide(sam, stale.id, revision=5), 409, "stale_revision")


async def test_check_8_a_user_without_a_missing_key_role_is_403(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.money(claim_facts(eur("1150.00")), approvers=["finance"]))
    error_of(await env.decide(sam, req.id), 403, "no_missing_key_for_role")
    error_of(await env.edit(sam, req, eur("900.00")), 403, "no_missing_key_for_role")
    assert await env.decisions(req.id) == []


async def test_check_8_precedes_the_edit_validation(env: Env) -> None:
    fei = await env.user(["finance"])
    req = await env.request()  # supervisor only
    error_of(await env.edit(fei, req, eur("2000.00")), 403, "no_missing_key_for_role")  # not 422


async def test_check_10_reject_and_takeover_need_a_required_role(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.money(claim_facts(eur("1150.00")), approvers=["finance"]))
    for decision in ("reject", "takeover"):
        error_of(await env.decide(sam, req.id, decision), 403, "no_missing_key_for_role")
    assert (await env.row(req.id))["status"] == "awaiting_approval"


async def test_body_is_validated_after_authentication(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    path = f"/v1/approvals/{req.id}/decision"
    resp = await env.call(sam, "POST", path, {"decision": "approve", "revision": 1, "bogus": 1})
    error_of(resp, 422, "validation_error")
    resp = await env.call(sam, "POST", path, {"decision": "maybe", "revision": 1})
    error_of(resp, 422, "validation_error")
    assert (await env.row(req.id))["status"] == "awaiting_approval"


async def test_reply_text_is_refused_on_a_decision_that_gives_no_key_and_null_is_fine(
    env: Env,
) -> None:
    """Plan §3.3: `reply_text` is in the schema (rest-api.md). M6.1 (change F) lets approve and
    edit carry one (tests/integration/test_m61_reply_text_pg.py); a reject or a takeover with a
    text stays 422 `edit_not_allowed`, and null is always fine (this test was "a value is M6")."""
    sam = await env.user(["supervisor"])
    req = await env.request()
    error_of(
        await env.decide(sam, req.id, "reject", reply_text="Dear buyer"), 422, "edit_not_allowed"
    )
    assert (await env.row(req.id))["status"] == "awaiting_approval"
    assert (await env.decide(sam, req.id, reply_text=None)).status_code == 200


# --- queue and detail --------------------------------------------------------------------------
async def test_queue_lists_awaiting_requests_by_missing_role(env: Env) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    two_key = await env.request(Spec.refund_2400())
    sup_only = await env.request()
    fin_only = await env.request(Spec.money(claim_facts(eur("1150.00")), approvers=["finance"]))

    async def ids(who: Any, role: str) -> set[str]:
        resp = await env.call(who, "GET", f"/v1/approvals?status=awaiting_approval&role={role}")
        assert resp.status_code == 200, resp.text
        return {i["id"] for i in items_of(resp.json())}

    sup_ids, fin_ids = await ids(sam, "supervisor"), await ids(fei, "finance")
    assert {str(two_key.id), str(sup_only.id)} <= sup_ids and str(fin_only.id) not in sup_ids
    assert {str(two_key.id), str(fin_only.id)} <= fin_ids and str(sup_only.id) not in fin_ids
    # role = a MISSING key role: after fei's key the finance queue no longer lists the request
    assert (await env.decide(fei, two_key.id)).status_code == 200
    assert str(two_key.id) not in await ids(fei, "finance")
    assert str(two_key.id) in await ids(sam, "supervisor")


async def test_queue_excludes_decided_requests_and_reports_the_fields(env: Env) -> None:
    sam = await env.user(["supervisor"])
    rejected = await env.request()
    pending = await env.request()
    assert (await env.decide(sam, rejected.id, "reject")).status_code == 200
    resp = await env.call(sam, "GET", "/v1/approvals?status=awaiting_approval&role=supervisor")
    by_id = {i["id"]: i for i in items_of(resp.json())}
    assert str(rejected.id) not in by_id
    item = by_id[str(pending.id)]
    assert item["status"] == "awaiting_approval"
    assert item["round"] == 0 and item["tier"] == "R3"
    assert set(item["approvers_required"]) == {"supervisor"}
    assert {"ticket_no", "assigned_to", "due_at", "keys_given"} <= set(item)


@pytest.mark.parametrize(
    ("roles", "status"),
    [(["supervisor"], 200), (["finance"], 200), (["compliance"], 200), (["specialist"], 403)],
)
async def test_queue_roles(env: Env, roles: list[str], status: int) -> None:
    who = await env.user(roles)
    resp = await env.call(who, "GET", "/v1/approvals?status=awaiting_approval&role=supervisor")
    assert resp.status_code == status, resp.text
    if status == 403:
        assert resp.json()["error"] == "role_not_permitted"


async def test_detail_shows_actions_verdicts_revision_and_decisions(env: Env) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    req = await env.request(Spec.refund_2400())
    resp = await env.call(sam, "GET", f"/v1/approvals/{req.id}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == str(req.id) and body["status"] == "awaiting_approval"
    assert body["revision"] == 1 and body["decisions"] == []
    assert [a["action_type"] for a in body["actions"]] == ["issue_refund"]
    assert body["verdicts"][0]["policy_version"] and body["verdicts"][0]["rule_ids"]
    assert "REF-TWO-KEY" in body["verdicts"][0]["rule_ids"]
    assert (await env.decide(fei, req.id)).status_code == 200
    body = (await env.call(sam, "GET", f"/v1/approvals/{req.id}")).json()
    assert [(d["user_id"], d["role_key"], d["decision"]) for d in body["decisions"]] == [
        (str(fei.id), "finance", "approve")
    ]
    error_of(await env.call(sam, "GET", f"/v1/approvals/{uuid.uuid4()}"), 404, "not_found")
    lee = await env.user(["specialist"])
    error_of(await env.call(lee, "GET", f"/v1/approvals/{req.id}"), 403, "role_not_permitted")


# --- reject -----------------------------------------------------------------------------------
async def test_reject_by_a_required_role_ends_the_request_and_enqueues_the_resume(
    env: Env,
) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    resp = await env.decide(sam, req.id, "reject", comment="photos show packaging damage only")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "rejected" and resp.json()["resume_enqueued"] is True
    row = await env.row(req.id)
    assert row["status"] == "rejected" and row["decided_at"] is not None
    assert await env.tokens(req.id) == []
    (d,) = await env.decisions(req.id)
    assert (d["user_id"], d["decision"], d["role_key"], d["pat_id"]) == (
        sam.id, "reject", None, sam.pat_id,
    )  # fmt: skip
    assert d["comment"] == "photos show packaging damage only"
    assert env.enqueuer.resumes == [req.id]


# --- takeover ---------------------------------------------------------------------------------
async def test_takeover_assigns_the_ticket_and_ends_pending_requests(env: Env) -> None:
    lee = await env.user(["specialist"])
    req = await env.request()
    other = await env.request(ticket_id=req.ticket_id)
    resp = await env.takeover(lee, req.ticket_id)
    assert resp.status_code == 200, resp.text
    t = await env.ticket_row(req.ticket_id)
    assert (t["assignee_id"], t["status"]) == (str(lee.id), "in_progress")
    assert await env.takeovers(req.ticket_id) == [lee.id]
    for r in (req, other):
        row = await env.row(r.id)
        assert row["status"] == "taken_over" and row["requested_by_user_id"] == lee.id
        assert row["decided_at"] is not None
    assert sorted(env.enqueuer.resumes) == sorted([req.id, other.id])
    (ev,) = await env.events(req.ticket_id, "ticket.taken_over")
    assert ev["actor"] == lee.actor and ev["payload"]["user_id"] == str(lee.id)
    assert {"open_approvals", "previous_assignee"} <= set(ev["payload"])
    assert len(await env.events(req.ticket_id, "approval.taken_over")) == 2
    assert await env.tokens(req.id) == []  # no token minted by a takeover


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("triaged", "in_progress"),
        ("reopened", "in_progress"),
        ("awaiting_customer", "in_progress"),
        ("human_review", "in_progress"),
        ("in_progress", "in_progress"),
        ("resolved", "resolved"),
        ("new", "new"),
    ],
)
async def test_takeover_moves_the_status_only_where_the_machine_allows(
    env: Env, status: str, expected: str
) -> None:
    lee = await env.user(["specialist"])
    ticket = await env.ticket(status=status)
    assert (await env.takeover(lee, ticket)).status_code == 200
    t = await env.ticket_row(ticket)
    assert (t["status"], t["assignee_id"]) == (expected, str(lee.id))


async def test_takeover_of_an_escalated_ticket_needs_compliance_or_admin(env: Env) -> None:
    lee = await env.user(["specialist"])
    comp = await env.user(["compliance"])
    admin = await env.user(["admin"])
    ticket = await env.ticket(status="escalated")
    await env.owner_sql(
        "UPDATE app.tickets SET escalated_to = 'compliance' WHERE id = :t", t=ticket
    )
    error_of(await env.takeover(lee, ticket), 403, "role_not_permitted")
    assert (await env.ticket_row(ticket))["assignee_id"] is None
    assert (await env.takeover(comp, ticket)).status_code == 200
    t = await env.ticket_row(ticket)
    assert (t["status"], t["assignee_id"]) == ("escalated", str(comp.id))  # not reopened
    assert (await env.takeover(admin, ticket)).status_code == 200
    assert (await env.ticket_row(ticket))["status"] == "escalated"


async def test_a_second_takeover_records_the_previous_assignee(env: Env) -> None:
    lee = await env.user(["specialist"])
    sam = await env.user(["supervisor"])
    ticket = await env.ticket(status="triaged")
    assert (await env.takeover(lee, ticket)).status_code == 200
    assert (await env.takeover(sam, ticket)).status_code == 200
    assert await env.takeovers(ticket) == [lee.id, sam.id]
    second = (await env.events(ticket, "ticket.taken_over"))[-1]
    assert second["payload"]["previous_assignee"] == str(lee.id)


async def test_takeover_leaves_an_approved_unclosed_request_to_the_worker(env: Env) -> None:
    """Plan §6.4 step 3: the API never closes a request; the worker voids it later."""
    sam = await env.user(["supervisor"])
    lee = await env.user(["specialist"])
    req = await env.request()
    assert (await env.decide(sam, req.id)).status_code == 200
    assert env.enqueuer.resumes == [req.id]
    assert (await env.takeover(lee, req.ticket_id)).status_code == 200
    assert (await env.row(req.id))["status"] == "approved"
    assert env.enqueuer.resumes == [req.id]  # nothing new to resume


async def test_takeover_as_a_decision_runs_the_same_transaction(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    resp = await env.decide(sam, req.id, "takeover")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "taken_over" and resp.json()["resume_enqueued"] is True
    row = await env.row(req.id)
    assert (row["status"], row["requested_by_user_id"]) == ("taken_over", sam.id)
    t = await env.ticket_row(req.ticket_id)
    assert t["assignee_id"] == str(sam.id)
    assert await env.takeovers(req.ticket_id) == [sam.id]
    assert env.enqueuer.resumes == [req.id]
    error_of(await env.decide(sam, req.id), 403, "requester_cannot_approve")


# --- T-API-2: two distinct keys ---------------------------------------------------------------
async def test_the_overpayment_refund_needs_finance_and_supervisor(env: Env) -> None:
    """06 "Large refunds need two keys" (EUR 2,400.00 = USD 2,592 at 1.08): the worker stores
    `approvers_required = {finance, supervisor}`; the API's fixture rows come from the engine."""
    req = await env.request(Spec.refund_2400())
    assert set((await env.row(req.id))["approvers_required"]) == {"finance", "supervisor"}


async def test_fei_then_sam_approve_with_two_distinct_approver_ids(env: Env) -> None:
    fei = await env.user(["finance"])
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.refund_2400())
    first = await env.decide(fei, req.id)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "awaiting_approval"
    assert first.json()["keys_missing"] == ["supervisor"]
    row = await env.row(req.id)
    assert row["status"] == "awaiting_approval" and row["approved_actions"] is None
    assert await env.tokens(req.id) == [] and env.enqueuer.resumes == []  # the graph stays parked
    second = await env.decide(sam, req.id)
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "approved" and second.json()["resume_enqueued"] is True
    assert second.json().get("keys_missing", []) == []
    row = await env.row(req.id)
    assert row["status"] == "approved" and row["decided_at"] is not None
    assert len(row["approved_actions"]) == 1
    (ev,) = await env.events(req.ticket_id, "approval.approved")
    assert ev["actor"] == sam.actor  # the last key
    assert set(ev["payload"]["approver_ids"]) == {str(fei.id), str(sam.id)}
    assert len(set(ev["payload"]["approver_ids"])) == 2
    assert set(ev["payload"]["approver_roles"]) == {"finance", "supervisor"}
    assert len(await env.tokens(req.id)) == 1
    assert env.enqueuer.resumes == [req.id]
    decisions = await env.decisions(req.id)
    assert [(d["user_id"], d["role_key"], d["pat_id"]) for d in decisions] == [
        (fei.id, "finance", fei.pat_id),
        (sam.id, "supervisor", sam.pat_id),
    ]


async def test_the_order_of_the_two_keys_does_not_matter(env: Env) -> None:
    fei = await env.user(["finance"])
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.refund_2400())
    first = await env.decide(sam, req.id)
    assert first.json()["keys_missing"] == ["finance"]
    assert (await env.decide(fei, req.id)).json()["status"] == "approved"


async def test_one_user_holding_both_roles_counts_once(env: Env) -> None:
    both = await env.user(["finance", "supervisor"])
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.refund_2400())
    first = await env.decide(both, req.id)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "awaiting_approval"
    assert len(first.json()["keys_missing"]) == 1
    (d,) = await env.decisions(req.id)
    assert d["role_key"] == "finance"  # the first missing role in the order finance, supervisor
    error_of(await env.decide(both, req.id), 403, "distinct_approvers_required")
    assert len(await env.decisions(req.id)) == 1
    done = await env.decide(sam, req.id)
    assert done.json()["status"] == "approved"
    (ev,) = await env.events(req.ticket_id, "approval.approved")
    assert set(ev["payload"]["approver_ids"]) == {str(both.id), str(sam.id)}


async def test_the_same_user_cannot_give_the_second_key_with_the_other_role(env: Env) -> None:
    both = await env.user(["finance", "supervisor"])
    req = await env.request(Spec.refund_2400())
    assert (await env.decide(both, req.id)).status_code == 200
    error_of(await env.decide(both, req.id), 403, "distinct_approvers_required")
    row = await env.row(req.id)
    assert row["status"] == "awaiting_approval"


async def test_a_credit_hold_buyer_between_200_and_2000_usd_needs_two_users(env: Env) -> None:
    """FR-HITL-04: supervisor + finance for a `credit_hold` buyer at USD 1,000."""
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    facts = claim_facts(usd("1000.00"), flags=("credit_hold",), fx="1")
    req = await env.request(Spec.money(facts))
    assert set((await env.row(req.id))["approvers_required"]) == {"finance", "supervisor"}
    first = await env.decide(sam, req.id)
    assert first.json()["keys_missing"] == ["finance"]
    error_of(await env.decide(sam, req.id), 403, "distinct_approvers_required")
    assert (await env.decide(fei, req.id)).json()["status"] == "approved"


async def test_a_single_required_role_approves_with_one_key(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    resp = await env.decide(sam, req.id)
    assert resp.status_code == 200 and resp.json()["status"] == "approved"
    assert (await env.row(req.id))["status"] == "approved"
    assert env.enqueuer.resumes == [req.id]


async def test_a_refused_decision_enqueues_nothing_and_writes_nothing(env: Env) -> None:
    lee = await env.user(["specialist"])
    req = await env.request()
    for resp in (await env.decide(lee, req.id), await env.decide(None, req.id)):
        assert resp.status_code in (401, 403)
    assert env.enqueuer.resume_attempts == [] and await env.decisions(req.id) == []


# --- T-API-5: approvers recomputed, widen only -----------------------------------------------
async def test_understated_approvers_are_widened_from_the_stored_facts(env: Env) -> None:
    """S11: the row says {supervisor}; the facts (EUR 2,400 overpayment, USD 2,592) say two keys."""
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    req = await env.request(Spec.money(
        claim_facts(eur("2400.00"), claim_type="overpayment"),
        tool="issue_refund",
        approvers=["supervisor"],
    ))  # fmt: skip
    assert (await env.row(req.id))["approvers_required"] == ["supervisor"]
    resp = await env.decide(sam, req.id)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "awaiting_approval" and resp.json()["keys_missing"] == [
        "finance"
    ]
    assert set((await env.row(req.id))["approvers_required"]) == {"finance", "supervisor"}
    (ev,) = await env.events(req.ticket_id, "approval.approvers_widened")
    assert ev["actor"] == sam.actor and ev["payload"]["user_id"] == str(sam.id)
    assert await env.tokens(req.id) == [] and env.enqueuer.resumes == []
    assert (await env.decide(fei, req.id)).json()["status"] == "approved"
    assert len(await env.events(req.ticket_id, "approval.approvers_widened")) == 1


async def test_approvers_are_never_narrowed_by_the_recomputation(env: Env) -> None:
    """The row asks for two keys, the facts alone would need one: the two stay."""
    sam = await env.user(["supervisor"])
    req = await env.request(
        Spec.money(claim_facts(eur("1150.00")), approvers=["finance", "supervisor"])
    )
    resp = await env.decide(sam, req.id)
    assert resp.json()["status"] == "awaiting_approval" and resp.json()["keys_missing"] == [
        "finance"
    ]
    assert set((await env.row(req.id))["approvers_required"]) == {"finance", "supervisor"}
    assert await env.events(req.ticket_id, "approval.approvers_widened") == []


async def test_an_action_without_a_policy_needs_a_supervisor_and_does_not_break_the_recompute(
    env: Env,
) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.policyless_contact())
    resp = await env.decide(sam, req.id)
    assert resp.status_code == 200 and resp.json()["status"] == "approved", resp.text


# --- T-API-6: key givers are re-checked at the last key -----------------------------------------
CAUSES = {
    "deactivated": "UPDATE app.users SET active = false WHERE id = :u",
    "role_removed": "UPDATE app.users SET roles = ARRAY['specialist'] WHERE id = :u",
    "pat_revoked": "UPDATE app.personal_access_tokens SET revoked_at = now() WHERE user_id = :u",
    "pat_expired": "UPDATE app.personal_access_tokens SET created_at = now() - interval '2 days',"
    " expires_at = now() - interval '1 second' WHERE user_id = :u",
}


@pytest.mark.parametrize("cause", sorted(CAUSES))
async def test_an_earlier_key_whose_giver_changed_does_not_count(env: Env, cause: str) -> None:
    fei = await env.user(["finance"])
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.refund_2400())
    assert (await env.decide(fei, req.id)).status_code == 200
    await env.owner_sql(CAUSES[cause], u=fei.id)
    resp = await env.decide(sam, req.id)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "awaiting_approval" and resp.json()["keys_missing"] == [
        "finance"
    ]
    row = await env.row(req.id)
    assert row["status"] == "awaiting_approval" and row["approved_actions"] is None
    assert await env.tokens(req.id) == [] and env.enqueuer.resumes == []
    (ev,) = await env.events(req.ticket_id, "approval.key_invalidated")
    assert ev["actor"].startswith("user:")
    assert ev["payload"]["approval_id"] == str(req.id)
    assert ev["payload"]["user_id"] == str(fei.id) and ev["payload"]["role_key"] == "finance"
    assert isinstance(ev["payload"]["cause"], str) and ev["payload"]["cause"]


async def test_a_replacement_key_completes_the_request_after_an_invalidation(env: Env) -> None:
    """After fei's key was invalidated, another finance user gives the finance key. (Plan §2.5's
    unique index on (approval_id, revision, role_key) would refuse the second finance row: the
    implementation must resolve that; reported as an ambiguity.)"""
    fei = await env.user(["finance"])
    sam = await env.user(["supervisor"])
    gil = await env.user(["finance"])
    req = await env.request(Spec.refund_2400())
    assert (await env.decide(fei, req.id)).status_code == 200
    await env.owner_sql(CAUSES["deactivated"], u=fei.id)
    assert (await env.decide(sam, req.id)).json()["keys_missing"] == ["finance"]
    done = await env.decide(gil, req.id)
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "approved"
    (ev,) = await env.events(req.ticket_id, "approval.approved")
    assert set(ev["payload"]["approver_ids"]) == {str(sam.id), str(gil.id)}


async def test_unchanged_key_givers_are_not_reported_invalid(env: Env) -> None:
    fei = await env.user(["finance"])
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.refund_2400())
    await env.decide(fei, req.id)
    assert (await env.decide(sam, req.id)).json()["status"] == "approved"
    assert await env.events(req.ticket_id, "approval.key_invalidated") == []
