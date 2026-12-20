# ruff: noqa: PT018, F811, F401
"""M5.4b T-API-3: an approver edits the amount of a money action (m5b-plan §3.4, FR-HITL-03).

Plan decisions bound here: "edit re-evaluated by the policy, amount above the proposal → 422
edit_exceeds_proposed_amount"; "an edit never removes a key (an approver cannot edit an amount
below a band to drop the second key)"; "keys of the old revision no longer count"; the editor's
decision row is "the first key of the new revision"; `payload_hash` is recomputed with
`policy.actions.payload_hash` (the same function as commerce-mcp, agent decision 23).
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from common.money import Money
from fakes.m54b_env import (
    BUYER,
    Env,
    SigningKeys,
    Spec,
    claim_facts,
    create_claim,
    eur,
    money_json,
    run_sync,
    usd,
)
from fakes.m54b_fixtures import env, signing_keys
from policy import evaluate
from policy.actions import payload_hash

pytestmark = pytest.mark.integration


async def unchanged(env: Env, req: Any) -> None:
    row = await env.row(req.id)
    assert (row["status"], row["revision"]) == ("awaiting_approval", 1)
    assert row["approved_actions"] is None
    assert await env.decisions(req.id) == []
    assert await env.events(req.ticket_id, "approval.decided") == []


async def test_edit_cannot_increase_the_amount(env: Env) -> None:
    """06 "Edit cannot increase the amount" (EUR 1,150.00 -> EUR 2,000.00)."""
    sam = await env.user(["supervisor"])
    req = await env.request()
    resp = await env.edit(sam, req, eur("2000.00"))
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"] == "edit_exceeds_proposed_amount"
    await unchanged(env, req)
    assert env.enqueuer.resumes == []


async def test_one_cent_above_the_proposal_is_refused_and_the_original_is_allowed(env: Env) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    resp = await env.edit(sam, req, eur(115001))
    assert resp.status_code == 422 and resp.json()["error"] == "edit_exceeds_proposed_amount"
    ok = await env.edit(sam, req, eur(115000))  # "<=": the original amount is not an increase
    assert ok.status_code == 200, ok.text


async def test_edit_down_gives_the_first_key_of_a_new_revision_and_recomputes_the_hash(
    env: Env,
) -> None:
    """06 "Approver edits the amount downward" at the API: EUR 1,150.00 -> EUR 900.00."""
    sam = await env.user(["supervisor"])
    req = await env.request()
    original = req.spec.actions[0]
    resp = await env.edit(sam, req, eur("900.00"), comment="2 cartons were repairable")
    assert resp.status_code == 200, resp.text
    row = await env.row(req.id)
    assert row["revision"] == 2 and row["status"] == "approved"  # the one required key
    (edited,) = row["approved_actions"]
    assert edited["payload"]["amount"] == money_json(eur("900.00"))
    assert edited["payload_hash"] == payload_hash("issue_credit_note", BUYER, edited["payload"])
    assert edited["payload_hash"] != original["payload_hash"]
    for unchanged_field in (
        "idempotency_key",
        "expected_version",
        "approval_version",
        "action_type",
        "so_no",
    ):
        assert edited[unchanged_field] == original[unchanged_field]
    assert row["actions"] == req.spec.actions  # the proposal itself is immutable
    (d,) = await env.decisions(req.id)
    assert (d["decision"], d["user_id"], d["role_key"], d["pat_id"]) == (
        "edit", sam.id, "supervisor", sam.pat_id,
    )  # fmt: skip
    assert d["edited_action"] == {"action_index": 0, "amount": money_json(eur("900.00"))}
    verdict = evaluate("claims_refunds", claim_facts(eur("900.00")))
    assert d["policy_version"] == verdict.policy_version
    assert d["comment"] == "2 cartons were repairable"
    (ev,) = await env.events(req.ticket_id, "approval.decided")
    assert ev["payload"]["decision"] == "edit"
    assert (
        ev["payload"]["action_index"],
        ev["payload"]["amount_from"],
        ev["payload"]["amount_to"],
    ) == (0, 115000, 90000)
    assert ev["policy_version"] == verdict.policy_version
    assert env.enqueuer.resumes == [req.id]


@pytest.mark.parametrize(
    ("amount", "code"),
    [
        (Money(amount_minor=0, currency="EUR"), "invalid_amount"),
        (Money(amount_minor=-100, currency="EUR"), "invalid_amount"),
        (Money(amount_minor=90000, currency="USD"), "edit_currency_mismatch"),
        (Money(amount_minor=999999, currency="USD"), "edit_currency_mismatch"),  # before "exceeds"
    ],
)
async def test_invalid_edits_are_422_and_change_nothing(env: Env, amount: Money, code: str) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    resp = await env.edit(sam, req, amount)
    assert resp.status_code == 422 and resp.json()["error"] == code, resp.text
    await unchanged(env, req)


@pytest.mark.parametrize("index", [1, 7, -1])
async def test_an_action_index_out_of_range_is_not_editable(env: Env, index: int) -> None:
    sam = await env.user(["supervisor"])
    req = await env.request()
    resp = await env.edit(sam, req, eur("900.00"), action_index=index)
    assert resp.status_code == 422 and resp.json()["error"] == "edit_not_allowed", resp.text
    await unchanged(env, req)


async def test_only_the_amount_of_a_money_action_is_editable(env: Env) -> None:
    sam = await env.user(["supervisor"])
    mixed = await env.request(Spec.money(claim_facts(eur("1150.00")), extra_first=[create_claim()]))
    resp = await env.edit(sam, mixed, eur("900.00"), action_index=0)  # create_claim (R1)
    assert resp.status_code == 422 and resp.json()["error"] == "edit_not_allowed", resp.text
    contact = await env.request(Spec.policyless_contact())
    resp = await env.edit(sam, contact, eur("1.00"), action_index=0)  # update_contact
    assert resp.status_code == 422 and resp.json()["error"] == "edit_not_allowed", resp.text
    await unchanged(env, mixed)
    await unchanged(env, contact)
    ok = await env.edit(sam, mixed, eur("900.00"))  # the credit note at index 1
    assert ok.status_code == 200, ok.text
    approved = (await env.row(mixed.id))["approved_actions"]
    assert approved[0] == mixed.spec.actions[0]  # the claim is untouched
    assert approved[1]["payload"]["amount"] == money_json(eur("900.00"))


async def test_an_edit_the_policy_refuses_is_422_and_changes_nothing(env: Env) -> None:
    """Re-evaluation: the stored facts now say a damage claim outside the 7-day window (reject)."""
    sam = await env.user(["supervisor"])
    facts = claim_facts(eur("1150.00"), delivered=date(2026, 11, 1))
    assert evaluate("claims_refunds", facts).decision == "reject"
    req = await env.request(Spec.money(facts, approvers=["supervisor"]))
    resp = await env.edit(sam, req, eur("900.00"))
    assert resp.status_code == 422 and resp.json()["error"] == "edit_rejected_by_policy", resp.text
    await unchanged(env, req)


async def test_an_edit_is_evaluated_at_its_own_amount(env: Env) -> None:
    """EUR 2,400 (two keys) edited to EUR 100: the verdict is re-run on EUR 100 (supervisor
    only), and the decision row carries its policy version."""
    sam = await env.user(["supervisor"])
    req = await env.request(Spec.refund_2400())
    resp = await env.edit(sam, req, eur("100.00"))
    assert resp.status_code == 200, resp.text
    (d,) = await env.decisions(req.id)
    assert d["policy_version"]


async def test_an_edit_never_removes_a_key(env: Env) -> None:
    """EUR 2,400 needs finance + supervisor; EUR 100 alone would need the supervisor only."""
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    req = await env.request(Spec.refund_2400())
    resp = await env.edit(sam, req, eur("100.00"))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "awaiting_approval" and resp.json()["keys_missing"] == [
        "finance"
    ]
    row = await env.row(req.id)
    assert set(row["approvers_required"]) == {"finance", "supervisor"} and row["revision"] == 2
    assert await env.tokens(req.id) == []
    done = await env.decide(fei, req.id, revision=2)
    assert done.json()["status"] == "approved"
    (token_row,) = await env.tokens(req.id)
    assert token_row["action_index"] == 0


async def test_keys_of_the_old_revision_no_longer_count(env: Env) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    req = await env.request(Spec.refund_2400())
    first = await env.decide(sam, req.id, revision=1)
    assert first.json()["keys_missing"] == ["finance"]
    edit = await env.edit(fei, req, eur("2000.00"), revision=1)  # still two keys (USD 2,160)
    assert edit.status_code == 200, edit.text
    assert edit.json()["status"] == "awaiting_approval"
    assert edit.json()["keys_missing"] == ["supervisor"]  # sam's key of revision 1 is gone
    assert (await env.row(req.id))["revision"] == 2
    again = await env.decide(sam, req.id, revision=2)  # one key per user PER revision
    assert again.status_code == 200 and again.json()["status"] == "approved", again.text
    (ev,) = await env.events(req.ticket_id, "approval.approved")
    assert ev["payload"]["revision"] == 2


async def test_a_decision_on_the_old_revision_is_409_after_an_edit(env: Env) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    req = await env.request(Spec.refund_2400())
    assert (await env.edit(fei, req, eur("2000.00"))).status_code == 200
    resp = await env.decide(sam, req.id, revision=1)
    assert resp.status_code == 409 and resp.json()["error"] == "stale_revision"
    for decision in ("reject", "takeover"):
        again = await env.decide(sam, req.id, decision, revision=1)
        assert again.status_code == 409 and again.json()["error"] == "stale_revision"
    assert (await env.row(req.id))["status"] == "awaiting_approval"


async def test_the_edit_limit_is_the_original_proposal_not_the_current_revision(env: Env) -> None:
    sam = await env.user(["supervisor"])
    fei = await env.user(["finance"])
    req = await env.request(Spec.refund_2400())
    assert (await env.edit(fei, req, eur("2000.00"))).status_code == 200
    up = await env.edit(
        sam, req, eur("2200.00"), revision=2
    )  # above revision 2, below the proposal
    assert up.status_code == 200, up.text
    assert (await env.row(req.id))["revision"] == 3
    over = await env.edit(sam, req, eur("2400.01"), revision=3)
    assert over.status_code == 422 and over.json()["error"] == "edit_exceeds_proposed_amount"


# --- property: an edit never removes a key (Hypothesis over amounts and bands) -------------------
def _example(
    keys: SigningKeys, claim_type: str, credit_hold: bool, original: int, fraction: int
) -> Any:
    async def body() -> None:
        env = Env(keys)
        try:
            editor = await env.user(["finance", "supervisor"])  # holds whichever key is missing
            flags = ("credit_hold",) if credit_hold else ()
            facts = claim_facts(eur(original), claim_type=claim_type, flags=flags)
            tool = "issue_refund" if claim_type == "overpayment" else "issue_credit_note"
            req = await env.request(Spec.money(facts, tool=tool))
            before = set((await env.row(req.id))["approvers_required"])
            over = await env.edit(editor, req, eur(original + 1))
            assert (
                over.status_code == 422 and over.json()["error"] == "edit_exceeds_proposed_amount"
            )
            assert (await env.row(req.id))["revision"] == 1
            edited = max(1, original * fraction // 100)
            resp = await env.edit(editor, req, eur(edited))
            row = await env.row(req.id)
            assert resp.status_code in (200, 422), resp.text
            if resp.status_code == 422:
                assert resp.json()["error"] == "edit_rejected_by_policy"
                assert (row["revision"], set(row["approvers_required"])) == (1, before)
            else:
                assert row["revision"] == 2
                after = set(row["approvers_required"])
                assert before <= after <= {"supervisor", "finance"}
        finally:
            await env.close()

    return run_sync(body)


@settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(
    claim_type=st.sampled_from(["damage", "overpayment"]),
    credit_hold=st.booleans(),
    original=st.integers(min_value=100, max_value=600_000),
    fraction=st.integers(min_value=0, max_value=100),
)
def test_property_an_edit_never_removes_a_key(
    signing_keys: SigningKeys, claim_type: str, credit_hold: bool, original: int, fraction: int
) -> None:
    _example(signing_keys, claim_type, credit_hold, original, fraction)
