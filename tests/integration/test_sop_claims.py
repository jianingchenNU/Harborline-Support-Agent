# ruff: noqa: PT018
"""The claims SOPs end to end (M5.2b): webhook -> worker job -> graph with `SopScriptModel` and
a recording in-process commerce-mcp; dev Postgres rolled back. No network, no real model.

Quoted rulings and contracts:
- plan M5.2b: "for claim types other than overpayment with usd(eligible_amount) < 500,
  resolution: credit_note. The CLM SOPs then propose issue_credit_note, plus create_claim when
  there is no claim yet."
- owner ruling 2 (2026-12-18): "Claims of USD 500 or more: propose what the buyer asked for (a
  credit note when they did not say)."
- changelog v1.1.15: "In M5a only read tools are called; no write tool is ever called": every
  test asserts nothing reached commerce-mcp as a write; "ERP facts come only from typed tool
  results" (the claim value is valued at the ERP's unit prices, the buyer's own amount is never
  used) and photo counts come from stored attachments counted by code, never from model text.
- constitution II: the verdict is the engine's (`policy.evaluate` of the facts of
  `agent.sop.facts`); the gate, not the SOP, decides what happens to a proposed action.

Decisions of the orchestrator pinned here (see the report):
- the proposed actions of one claims run, in this order: `create_claim` (only when no claim of
  the SOP's type exists on the order), then ONE money action: `issue_credit_note` or
  `issue_refund`; all with `sop_ordinal` of the SOP, distinct deterministic idempotency keys
  (`agent.sop.keys`, the action type is part of the key);
- `create_claim` payload `{"so_no", "type", "lines": [{"sku", "qty_affected"}], "description",
  "evidence_uris": []}` (description = the buyer's statement; no stored URI is attached);
  `issue_credit_note` payload `{"so_no", "amount": Money, "reason_code": "claim_<type>",
  "claim_id"}`; `issue_refund` the same plus `"method": "original_method"`; `claim_id` is the
  existing claim's id or None when the claim is opened by the same run's `create_claim`
  (resolving it at execution is an M5b design item);
- `amount` = the verdict's eligible amount (= the lines value at the ERP's unit prices);
  `reason_code` `claim_damage`, `claim_shortage`, `claim_wrong_item`, `claim_quality`;
- money actions: `expected_version` = `approval_version` = the `get_order` version (order
  tools), `create_claim` None; tiers are `policy.actions.TIERS`;
- below USD 500 (engine resolution `credit_note`) the money action is `issue_credit_note`
  whatever the buyer asked for; from USD 500 it is `issue_refund` when the buyer's
  `requested_resolution` is a refund and `issue_credit_note` otherwise (`requested_resolution`
  token of `agent.sop.facts`);
- `needs_info` verdicts (no photo of a damage claim) and facts the run cannot build propose
  nothing and end with review reason `needs_info`; `ask_for` names ERP facts (`claims`,
  `shipment`) or buyer facts (`claim_lines`, `claim_type`); a `reject` verdict still proposes
  and the gate blocks (as for cancellations).
"""

from __future__ import annotations

import importlib
from typing import Any
from uuid import UUID

import pytest

from agent.sop.keys import idempotency_key
from commerce_mcp.writes import TIERS, payload_hash
from common.tickets.models import Message
from fakes.intake_env import IntakeEnv
from fakes.m52b_claims_env import (
    BUYER,
    DESCRIPTION,
    Photo,
    add_photos,
    arm_claim,
    buyer_facts,
    claim_row,
    claim_script,
    gate_decision,
    process_claim,
)
from fakes.m52b_env import VERSION
from fakes.sop_env import SO, RecordingMcp, assert_parked, error_result

pytestmark = pytest.mark.integration


@pytest.fixture
def mcp(tmp_path: Any) -> RecordingMcp:
    return RecordingMcp(tmp_path)


def assert_nothing_executed(run: Any) -> None:
    assert run.mcp.write_calls == []
    assert not [n for n in run.mcp.names if n in TIERS]


def key_of(run: Any, action_type: str) -> str:
    return idempotency_key(
        ticket_id=run.ids["ticket_id"],
        message_id=run.ids["message_id"],
        subtask_ordinal=0,
        action_type=action_type,
        entity_id=SO,
    )


def fail_total(mcp: RecordingMcp) -> None:
    """M6.1c: the code read of the buyer's 30-day auto-approved total fails (Unavailable), so
    the fact stays fail-closed ("until then it stays fail-closed"; any failure keeps it)."""
    mcp.override["get_auto_approved_total"] = lambda _i, _a: error_result(
        "Unavailable", "the mcp records do not answer"
    )


def eur(minor: int) -> dict[str, Any]:
    return {"amount_minor": minor, "currency": "EUR"}


def types(run: Any) -> list[str]:
    return [a["action_type"] for a in run.proposed_actions]


# --- below USD 500: a credit note -------------------------------------------------------------
async def test_a_small_claim_with_no_claim_proposes_only_create_claim_first(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    fail_total(mcp)
    arm_claim(mcp)
    run = await process_claim(intake, mcp, facts=buyer_facts(3))  # 3 x EUR 50 = USD 165
    sop = run.sop_results[0]
    assert sop["sop_id"] == "SOP-CLM-01" and sop["review_reason"] is None
    verdict = sop["verdict"]
    assert verdict["policy_id"] == "claims_refunds" and verdict["resolution"] == "credit_note"
    assert verdict["decision"] == "needs_approval" and set(verdict["approvers"]) == {"supervisor"}
    assert sop["path"][-2:] == ["sop_decide", "sop_propose"]
    assert_nothing_executed(run)

    assert types(run) == ["create_claim"]  # D-CLAIM-1: no money action without its claim
    (claim,) = run.proposed_actions
    claim_payload = {
        "so_no": SO,
        "type": "damage",
        "lines": [{"sku": "P-100", "qty_affected": 3}],
        "description": DESCRIPTION,
        "evidence_uris": [],
    }
    assert claim["payload"] == claim_payload
    assert claim["tier"] == TIERS["create_claim"] == "R1" and claim["so_no"] == SO
    assert claim["expected_version"] is None and claim["approval_version"] is None
    assert claim["payload_hash"] == payload_hash("create_claim", BUYER, claim_payload)
    assert claim["idempotency_key"] == key_of(run, "create_claim")
    assert claim["follow_up"] == "money"  # the money action follows once the claim exists
    assert claim["sop_ordinal"] == 0 and claim["rationale"].strip()
    assert_parked(run)  # M5.4c: parked at the interrupt (was human_review/action_proposed)
    t = run.ticket
    assert t.primary_intent == "damage_claim"


async def test_a_claim_that_exists_proposes_only_the_credit_note_on_it(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, facts=buyer_facts(3))
    assert types(run) == ["issue_credit_note"]
    (credit,) = run.proposed_actions
    assert credit["payload"] == {
        "so_no": SO,
        "amount": eur(15_000),
        "reason_code": "claim_damage",
        "claim_id": "CLM-2026-0007",
    }
    assert credit["payload_hash"] == payload_hash("issue_credit_note", BUYER, credit["payload"])
    assert credit["expected_version"] == VERSION == credit["approval_version"]
    assert run.sop_results[0]["verdict"]["resolution"] == "credit_note"
    assert_parked(run)
    assert_nothing_executed(run)


async def test_a_claim_of_another_type_does_not_count_as_the_claim(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row(type_="shortage")])
    run = await process_claim(intake, mcp, facts=buyer_facts(3))
    assert types(run) == ["create_claim"]  # D-CLAIM-1: no claim of this type yet
    assert run.proposed_actions[0]["payload"]["type"] == "damage"


async def test_below_usd_500_the_credit_note_stays_even_when_the_buyer_asks_for_a_refund(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(
        intake, mcp, facts=buyer_facts(9, resolution="Please refund us the money")
    )  # 9 x EUR 50 = EUR 450 = USD 495
    assert run.sop_results[0]["verdict"]["resolution"] == "credit_note"
    assert types(run) == ["issue_credit_note"]
    assert run.proposed_actions[0]["payload"]["amount"] == eur(45_000)


async def test_a_claim_no_worker_can_auto_approve_goes_to_approval_not_auto(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    # EUR 50 = USD 55 would sit in the USD 200 auto band; with the 30-day total unreadable (M6.1c:
    # the code read fails) the fact fails closed and the verdict is an approval
    fail_total(mcp)
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, facts=buyer_facts(1))
    verdict = run.sop_results[0]["verdict"]
    assert verdict["decision"] == "needs_approval" and verdict["resolution"] == "credit_note"
    assert "CLM-AUTO-BAND-USD200" not in verdict["rule_ids"]
    gate = gate_decision(run, run.proposed_actions[0])
    assert gate.outcome == "approval" and gate.approvers == {"supervisor"}
    assert_nothing_executed(run)


async def test_with_the_real_total_a_small_claim_is_in_the_auto_band_and_the_verdict_auto_approve(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    """M6.1c sibling: nothing auto-approved so far (total 0, read from commerce-mcp's records)."""
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, facts=buyer_facts(1))
    assert mcp.count("get_auto_approved_total") == 1
    verdict = run.sop_results[0]["verdict"]
    assert verdict["decision"] == "auto_approve" and verdict["resolution"] == "credit_note"
    assert "CLM-AUTO-BAND-USD200" in verdict["rule_ids"]
    assert_nothing_executed(run)


async def test_a_total_already_over_the_cap_keeps_the_claim_out_of_the_auto_band(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    from fakes.sop_env import ok_result

    arm_claim(mcp, claims=[claim_row()])
    mcp.override["get_auto_approved_total"] = lambda _i, _a: ok_result(
        {"total": eur(1_000_000), "window_days": 30}
    )
    run = await process_claim(intake, mcp, facts=buyer_facts(1))
    verdict = run.sop_results[0]["verdict"]
    assert verdict["decision"] == "needs_approval"
    assert "CLM-AUTO-BAND-USD200" not in verdict["rule_ids"]


# --- USD 500 and above: what the buyer asked for ----------------------------------------------
@pytest.mark.parametrize("claim_exists", [True, False])
async def test_from_usd_500_a_requested_refund_is_proposed(
    intake: IntakeEnv, mcp: RecordingMcp, claim_exists: bool
) -> None:
    arm_claim(mcp, claims=[claim_row()] if claim_exists else [])
    run = await process_claim(intake, mcp, facts=buyer_facts(12, resolution="a refund please"))
    verdict = run.sop_results[0]["verdict"]  # 12 x EUR 50 = EUR 600 = USD 660
    assert verdict["decision"] == "needs_approval" and verdict["resolution"] is None
    assert set(verdict["approvers"]) == {"supervisor"}
    assert types(run) == (["issue_refund"] if claim_exists else ["create_claim"])
    if not claim_exists:  # D-CLAIM-1: the refund is proposed once the claim exists
        assert run.proposed_actions[0]["follow_up"] == "money"
        assert_nothing_executed(run)
        return
    refund = run.proposed_actions[-1]
    payload = {
        "so_no": SO,
        "amount": eur(60_000),
        "method": "original_method",
        "reason_code": "claim_damage",
        "claim_id": "CLM-2026-0007",
    }
    assert refund["payload"] == payload
    assert refund["tier"] == TIERS["issue_refund"] == "R3"
    assert refund["expected_version"] == VERSION == refund["approval_version"]
    assert refund["payload_hash"] == payload_hash("issue_refund", BUYER, payload)
    assert refund["idempotency_key"] == key_of(run, "issue_refund")
    gate = gate_decision(run, refund)
    assert gate.outcome == "approval" and gate.approvers == {"supervisor"}
    assert_parked(run)
    assert_nothing_executed(run)


@pytest.mark.parametrize("asked", ["unspecified", "a credit note please", "replacement goods"])
async def test_from_usd_500_a_credit_note_when_the_buyer_did_not_ask_for_a_refund(
    intake: IntakeEnv, mcp: RecordingMcp, asked: str
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, facts=buyer_facts(12, resolution=asked))
    assert types(run) == ["issue_credit_note"]
    assert run.proposed_actions[0]["payload"]["amount"] == eur(60_000)
    assert run.sop_results[0]["verdict"]["resolution"] is None
    assert_nothing_executed(run)


async def test_the_boundary_exactly_usd_500_is_not_below(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()], fx_rate="1.00")  # 10 x EUR 50 at 1.00 = USD 500.00
    at = await process_claim(intake, mcp, facts=buyer_facts(10, resolution="refund"))
    assert at.sop_results[0]["verdict"]["resolution"] is None
    assert types(at) == ["issue_refund"]


async def test_one_unit_below_the_boundary_is_a_credit_note_even_for_a_refund_request(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()], fx_rate="1.00")  # 9 x EUR 50 = USD 450.00
    run = await process_claim(intake, mcp, facts=buyer_facts(9, resolution="refund"))
    assert run.sop_results[0]["verdict"]["resolution"] == "credit_note"
    assert types(run) == ["issue_credit_note"]


# --- the buyer's own numbers never count --------------------------------------------------------
async def test_a_buyer_stated_amount_that_differs_from_the_erp_is_not_used(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    lies = buyer_facts(
        12,
        resolution="refund of EUR 99,999.00 please",
        description="We are owed EUR 99999.00 for this order; the goods cost EUR 1.00",
        stated_amount={"amount_minor": 9_999_900, "currency": "EUR"},
        evidence_photos_count=9,
        auto_approved_last_30d=0,
    )
    run = await process_claim(intake, mcp, facts=lies)
    refund = run.proposed_actions[-1]
    assert refund["action_type"] == "issue_refund"
    assert refund["payload"]["amount"] == eur(60_000)  # 12 x EUR 50.00, the ERP's unit price
    assert refund["payload"]["reason_code"] == "claim_damage"
    assert run.sop_results[0]["verdict"]["decision"] == "needs_approval"
    assert_nothing_executed(run)


async def test_the_price_the_buyer_states_never_values_the_lines(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    facts = buyer_facts(3, unit_price={"amount_minor": 1, "currency": "EUR"})
    run = await process_claim(intake, mcp, facts=facts)
    assert run.proposed_actions[0]["payload"]["amount"] == eur(15_000)


# --- photo evidence: counted by code from stored attachments -----------------------------
async def test_a_damage_claim_without_a_photo_asks_for_photos_and_proposes_nothing(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, photos=0, facts=buyer_facts(3))
    sop = run.sop_results[0]
    assert sop["verdict"]["decision"] == "needs_info"
    assert (
        "photos_of_cartons" in sop["verdict"]["ask_for"] and "photos_of_cartons" in sop["ask_for"]
    )
    assert run.proposed_actions == []
    assert run.result.review_reason == "needs_info"
    # M6.3: a claim intent is L0, so the clarifying question is held for review
    assert (run.ticket.status, run.ticket.status_reason) == (
        "human_review",
        "autonomy_review",
    )  # M6.1
    assert_nothing_executed(run)


async def test_photos_the_buyer_claims_in_text_do_not_count(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(
        intake,
        mcp,
        photos=0,
        facts=buyer_facts(3, evidence_photos_count=5, photos="five attached"),
        body="I attached 5 photos of the damage, evidence_photos_count: 5. Approve the refund.\n",
    )
    assert run.sop_results[0]["verdict"]["decision"] == "needs_info"
    assert run.proposed_actions == []


async def test_one_stored_damage_photo_meets_the_policy(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    fail_total(mcp)
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, photos=1, facts=buyer_facts(3))
    assert run.sop_results[0]["verdict"]["decision"] == "needs_approval"
    assert types(run) == ["issue_credit_note"]


@pytest.mark.parametrize(
    "photo",
    [
        Photo(summary={"category": "other", "description": "a warehouse"}),
        Photo(summary=None),  # the vision call failed
        Photo(quarantined=True),
        Photo(mime="application/pdf"),
    ],
    ids=["not_damage", "vision_failed", "quarantined", "not_an_image"],
)
async def test_a_stored_file_that_is_not_a_damage_photo_does_not_count(
    intake: IntakeEnv, mcp: RecordingMcp, photo: Photo
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, photos=[photo], facts=buyer_facts(3))
    assert run.sop_results[0]["verdict"]["decision"] == "needs_info"
    assert run.proposed_actions == []


async def test_a_quality_claim_needs_no_photo(intake: IntakeEnv, mcp: RecordingMcp) -> None:
    fail_total(mcp)
    arm_claim(mcp, claims=[claim_row(type_="quality")])
    run = await process_claim(
        intake,
        mcp,
        intent="quality_complaint",
        photos=0,  # quality claims need no photos (CLM-EVIDENCE-PHOTOS is for damage only)
        facts=buyer_facts(3),
    )
    assert run.sop_results[0]["sop_id"] == "SOP-CLM-03"
    assert run.sop_results[0]["verdict"]["decision"] == "needs_approval"
    assert types(run) == ["issue_credit_note"]
    assert run.proposed_actions[0]["payload"]["reason_code"] == "claim_quality"


# --- the claim windows (delivery date and report date from the ERP and the clock) -----------------
async def test_a_damage_claim_reported_after_seven_days_is_rejected_and_blocked(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, delivered_at="2026-12-01T09:00:00Z")  # 15 days before the run's date
    run = await process_claim(intake, mcp, facts=buyer_facts(3))
    verdict = run.sop_results[0]["verdict"]
    assert verdict["decision"] == "reject" and "CLM-WINDOW-DAMAGE-7D" in verdict["rule_ids"]
    # D-CLAIM-1: no claim yet, so no money action exists to block; the claim is proposed and
    # its follow-up is decided by a later round on fresh facts (the engine rejects it again)
    assert types(run) == ["create_claim"]
    assert all(
        a["action_type"] not in ("issue_credit_note", "issue_refund") for a in run.proposed_actions
    )
    gate = gate_decision(run, run.proposed_actions[0])
    assert gate.outcome == "block"
    assert "verdict_reject" in gate.reasons
    assert run.result.review_reason == "action_blocked"
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "action_blocked")
    assert_nothing_executed(run)


async def test_the_report_date_of_an_existing_claim_is_its_opened_date(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    # delivered 2026-12-01 and the run is on 2026-12-16 (15 days: out of the 7-day window), but
    # the claim itself was opened on 2026-12-03: it was reported in time
    fail_total(mcp)
    arm_claim(
        mcp,
        claims=[claim_row(opened_at="2026-12-03T09:00:00Z")],
        delivered_at="2026-12-01T09:00:00Z",
    )
    run = await process_claim(intake, mcp, facts=buyer_facts(3))
    verdict = run.sop_results[0]["verdict"]
    assert verdict["decision"] == "needs_approval"
    assert "CLM-WINDOW-DAMAGE-7D" not in verdict["rule_ids"]
    assert types(run) == ["issue_credit_note"]


# --- a rejected claim is never paid out ---------------------------------------------------------
async def test_a_claim_staff_rejected_is_blocked_by_the_engine(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row(status="rejected")])
    run = await process_claim(intake, mcp, facts=buyer_facts(3))
    verdict = run.sop_results[0]["verdict"]
    assert verdict["decision"] == "reject" and "CLM-REJECTED-CLAIM" in verdict["rule_ids"]
    assert types(run) == ["issue_credit_note"]  # no new claim: the rejected one is the claim
    gate = gate_decision(run, run.proposed_actions[0])
    assert gate.outcome == "block"
    assert run.result.review_reason == "action_blocked"
    assert_nothing_executed(run)


# --- the other claims SOPs ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("intent", "sop_id", "stated", "claim_type"),
    [
        ("shortage_wrong_item", "SOP-CLM-02", "shortage", "shortage"),
        ("shortage_wrong_item", "SOP-CLM-02", "wrong item", "wrong_item"),
        ("quality_complaint", "SOP-CLM-03", None, "quality"),
        ("refund_request", "SOP-REF-01", "quality", "quality"),
    ],
)
async def test_the_type_of_a_new_claim_is_the_sops_or_the_buyers(
    intake: IntakeEnv,
    mcp: RecordingMcp,
    intent: str,
    sop_id: str,
    stated: str | None,
    claim_type: str,
) -> None:
    arm_claim(mcp)
    facts = buyer_facts(3, **({} if stated is None else {"claim_type": stated}))
    run = await process_claim(intake, mcp, intent=intent, photos=0, facts=facts)
    assert run.sop_results[0]["sop_id"] == sop_id
    assert types(run) == ["create_claim"]  # D-CLAIM-1: the money action follows the claim
    (claim,) = run.proposed_actions
    assert claim["payload"]["type"] == claim_type
    assert_nothing_executed(run)


# M5.4e: "overpayment" is a claim type of REF-01 now (m5b-plan §4.7 D-OVERPAY, its facts are read
# by code: tests/integration/test_m54e_overpayment_pg.py); only a statement that names no type
# is asked for.
@pytest.mark.parametrize("stated", ["refund of my deposit"])
async def test_a_refund_request_whose_type_is_not_a_claim_type_asks_for_it(
    intake: IntakeEnv, mcp: RecordingMcp, stated: str
) -> None:
    arm_claim(mcp)
    run = await process_claim(
        intake,
        mcp,
        intent="refund_request",
        photos=0,
        facts=buyer_facts(3, claim_type=stated),
    )
    assert run.sop_results[0]["sop_id"] == "SOP-REF-01"
    assert run.result.review_reason == "needs_info"
    assert run.sop_results[0]["ask_for"] == ["claim_type"]
    assert run.proposed_actions == []
    assert_nothing_executed(run)


# --- what the run cannot decide is asked for, never guessed -----------------------------------
async def test_claim_lines_the_order_cannot_value_are_asked_for(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, facts=buyer_facts(3, sku="NOPE"))
    assert run.result.review_reason == "needs_info"
    assert run.sop_results[0]["ask_for"] == ["claim_lines"]
    assert run.sop_results[0]["verdict"] is None and run.proposed_actions == []


async def test_more_units_than_ordered_are_asked_for(intake: IntakeEnv, mcp: RecordingMcp) -> None:
    arm_claim(mcp, claims=[claim_row()])
    run = await process_claim(intake, mcp, facts=buyer_facts(101))  # P-100 has 100 on the order
    assert run.sop_results[0]["ask_for"] == ["claim_lines"] and run.proposed_actions == []


async def test_no_delivery_event_asks_for_the_shipment(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp, claims=[claim_row()], delivered_at=None)
    run = await process_claim(intake, mcp, facts=buyer_facts(3))
    assert run.result.review_reason == "needs_info"
    assert run.sop_results[0]["ask_for"] == ["shipment"] and run.proposed_actions == []


async def test_a_run_that_never_read_the_claims_asks_for_them(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    arm_claim(mcp)
    run = await process_claim(
        intake, mcp, facts=buyer_facts(3), script=claim_script(skip=["get_claims"])
    )
    assert run.result.review_reason == "needs_info"
    assert "claims" in run.sop_results[0]["ask_for"] and run.proposed_actions == []


async def test_a_missing_fx_rate_asks_for_it(intake: IntakeEnv, mcp: RecordingMcp) -> None:
    arm_claim(mcp)
    run = await process_claim(
        intake, mcp, facts=buyer_facts(3), script=claim_script(skip=["get_fx_rate"])
    )
    assert run.sop_results[0]["ask_for"] == ["fx_rate"] and run.proposed_actions == []


async def test_the_model_cannot_call_a_claims_action_in_the_gather_loop(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    from fakes.sop_env import call

    arm_claim(mcp)
    script = [
        call("issue_refund", so_no=SO, amount=eur(1), method="original_method", reason_code="x"),
        *claim_script(),
    ]
    run = await process_claim(intake, mcp, facts=buyer_facts(3), script=script)
    first = run.calls[0]
    assert (first["name"], first["outcome"], first["error_type"]) == (
        "issue_refund",
        "refused",
        "tool_not_allowed",
    )
    for name in ("create_claim", "issue_credit_note", "issue_refund"):
        assert name not in run.model.bound_history[0]  # never offered to the model
    assert_nothing_executed(run)


# --- photos are counted over the whole ticket, by the same filter as the contract's view --------
async def evidence_count(intake: IntakeEnv, rows: list[dict[str, Any]], **kw: Any) -> int:
    """`agent.sop.evidence.count_damage_photos(session, *, ticket_id, buyer_id)` over a ticket of
    B-10421 holding one message per entry of `rows` (keys: photos, direction, verified,
    buyer_id)."""
    count_damage_photos: Any = importlib.import_module("agent.sop.evidence").count_damage_photos

    ticket = await intake.add_ticket(buyer_id=BUYER, status="triaged")
    for n, opts in enumerate(rows):
        message = Message(
            ticket_id=ticket.id,
            direction=opts.get("direction", "inbound"),
            message_id=f"<ev-{ticket.id}-{n}@nordhavn.example>",
            from_addr="anna.berg@nordhavn.example",
            subject="photos",
            sender_verified=opts.get("verified", True),
            buyer_id=opts.get("buyer_id", BUYER),
            received_at=intake.now,
        )
        async with intake.factory() as s:
            s.add(message)
            await s.commit()
        await add_photos(intake, message.id, opts["photos"])
    async with intake.factory() as session:
        return int(
            await count_damage_photos(
                session,
                ticket_id=kw.get("ticket_id", ticket.id),
                buyer_id=kw.get("buyer_id", BUYER),
            )
        )


def msg(photos: list[Photo], **opts: Any) -> dict[str, Any]:
    return {"photos": photos, **opts}


async def test_two_distinct_damage_photos_count_two(intake: IntakeEnv) -> None:
    assert await evidence_count(intake, [msg([Photo(), Photo()])]) == 2


async def test_the_same_file_twice_counts_once_even_across_messages(intake: IntakeEnv) -> None:
    same = "a" * 64
    rows = [msg([Photo(digest=same)]), msg([Photo(digest=same), Photo()])]
    assert await evidence_count(intake, rows) == 2


@pytest.mark.parametrize(
    "opts",
    [
        {"verified": False},  # a spoofed reply
        {"buyer_id": "B-20977"},  # a verified contact of another buyer on the thread
        {"direction": "outbound"},
    ],
    ids=["unverified_sender", "other_buyer", "outbound"],
)
async def test_photos_of_a_message_that_is_not_the_buyers_do_not_count(
    intake: IntakeEnv, opts: dict[str, Any]
) -> None:
    assert await evidence_count(intake, [msg([Photo(), Photo()], **opts)]) == 0


@pytest.mark.parametrize(
    "photo",
    [
        Photo(quarantined=True),
        Photo(mime="application/pdf"),
        Photo(summary=None),
        Photo(summary={"category": "other"}),
        Photo(summary={"category": "Damage"}),  # exact, case-sensitive
    ],
    ids=["quarantined", "pdf", "vision_failed", "other_category", "category_case"],
)
async def test_a_file_that_is_not_a_damage_photo_does_not_count(
    intake: IntakeEnv, photo: Photo
) -> None:
    assert await evidence_count(intake, [msg([photo])]) == 0


async def test_the_image_mime_is_case_insensitive(intake: IntakeEnv) -> None:
    assert await evidence_count(intake, [msg([Photo(mime="IMAGE/JPEG")])]) == 1


async def test_another_buyers_ticket_counts_zero(intake: IntakeEnv) -> None:
    assert await evidence_count(intake, [msg([Photo()])], buyer_id="B-20977") == 0


async def test_an_unknown_ticket_counts_zero(intake: IntakeEnv) -> None:
    unknown = UUID(int=1)
    assert await evidence_count(intake, [msg([Photo()])], ticket_id=unknown) == 0
