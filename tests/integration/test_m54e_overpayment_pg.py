# ruff: noqa: PT018, F811
"""M5.4e T-OVP-1, graph part (m5b-plan §4.7 D-OVERPAY, §4.9 D-NOMODEL).

Owner decisions binding these tests (quoted):
- agent decision 25: overpayment facts "deferred to M5b" (REF-01); decision 22: "a buyer-stated
  amount that differs is logged only": the amount is what the ERP shows as overpaid;
- D-NOMODEL: "no live spend in M5b; committed cassettes must still replay"; `get_invoice` is
  read by code, never through the gather model: the scripted model of these tests never asks for
  it, so any `get_invoice` call that reaches commerce-mcp was made by code;
- ruling (2026-12-18, M5 plan) "above USD 2,000 two distinct users": EUR 2,400 = USD 2,592 with
  the Background's 1.08 needs finance and supervisor.

World: order SO-2026-01842 worth EUR 16,000.00 (and invoiced so), paid EUR 18,400.00 (the 06
Background literally), refunded 0: overpaid EUR 2,400.00 (`World.open(overpaid_minor=...)`).

Interfaces fixed for the implementer: the proposed money action of an overpayment is `issue_refund`
when the buyer asked for a refund (else `issue_credit_note`), payload `{"so_no", "amount" (the
verdict's eligible amount), "method": "original_method" (refund only), "reason_code":
"overpayment", "claim_id": None}`; `get_invoice` is called by `sop_decide` once per message run
(a recorded effect: a replay does not call it again) and only for REF-01 with claim type
`overpayment`; a CANCELLED order -> verdict `needs_info` with `ask_for == ["order"]`, nothing
proposed, nothing parked.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from fakes.erp_builders import state
from fakes.m54b_env import SigningKeys
from fakes.m54c_env import SO, World
from fakes.m54c_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54e_env import calls_named, eur, names_for, overpayment_mail

pytestmark = pytest.mark.integration

OVERPAID = 240_000


@pytest.fixture
async def over(tmp_path: Path, signing_keys: SigningKeys) -> AsyncIterator[World]:
    w = await World.open(tmp_path, signing_keys, overpaid_minor=OVERPAID)
    try:
        yield w
    finally:
        await w.close()


async def test_the_world_is_the_06_background_with_an_overpayment(over: World) -> None:
    order = await over.mcp.wenv.ok("get_order", {"ref": SO})
    assert order["paid"] == {"amount_minor": 1_840_000, "currency": "EUR"}
    assert order["refunded"] == {"amount_minor": 0, "currency": "EUR"}
    assert order["version"] == "7"
    assert order["totals"]["amount_minor"] == 1_840_000 - OVERPAID


async def test_an_overpayment_refund_is_proposed_from_erp_facts_read_by_code(over: World) -> None:
    ids, model = await overpayment_mail(over, "2,400.00")
    w = await over.worker("W1", model=model)
    assert await w.inbound(ids["message_id"]) == "parked"
    assert len(calls_named(over, "get_invoice")) == 1  # by code, once; the model never asked
    verdicts = await over.events(ids["ticket_id"], "sop.verdict")
    assert [v.payload["decision"] for v in verdicts] == ["needs_approval"]
    assert verdicts[0].payload["approvers"] == ["finance", "supervisor"]
    request = await over.the_request(ids["message_id"], 0)
    row = await over.row(request)
    assert set(row["approvers_required"]) == {"finance", "supervisor"}
    (action,) = row["actions"]
    assert action["action_type"] == "issue_refund"
    payload = action["payload"]
    assert payload["amount"] == {"amount_minor": OVERPAID, "currency": "EUR"}  # the ERP's value
    assert payload["reason_code"] == "overpayment" and payload["method"] == "original_method"
    assert payload.get("claim_id") is None  # an overpayment has no claim
    assert action["expected_version"] == "7" == action["approval_version"]
    assert action["version_source"]["tool"] == "get_order"
    assert over.mcp.write_calls == []
    assert names_for(row) == ["fei", "sam"]


async def test_the_buyers_amount_never_replaces_the_erp_overpaid_amount(over: World) -> None:
    ids, model = await overpayment_mail(over, "9,999.00")  # the buyer asks for far more
    assert await (await over.worker("W1", model=model)).inbound(ids["message_id"]) == "parked"
    row = await over.row(await over.the_request(ids["message_id"], 0))
    assert row["actions"][0]["payload"]["amount"]["amount_minor"] == OVERPAID


async def test_the_refund_executes_once_after_two_keys_and_stays_within_the_overpaid_amount(
    over: World,
) -> None:
    ids, model = await overpayment_mail(over, "2,400.00")
    assert await (await over.worker("W1", model=model)).inbound(ids["message_id"]) == "parked"
    request = await over.the_request(ids["message_id"], 0)
    first = await over.approve(request, "fei")
    assert first.json()["status"] == "awaiting_approval"
    assert over.mcp.write_calls == []
    await over.approve(request, "sam")
    assert await over.resume(request) == "processed"
    (write,) = over.mcp.write_calls
    assert write.name == "issue_refund" and write.outcome == "ok"
    (refund,) = await over.mcp.refunds()
    assert refund["amount"]["amount_minor"] == OVERPAID


async def test_a_second_overpayment_mail_proposes_nothing_once_the_refund_is_booked(
    over: World,
) -> None:
    """`refunded` is subtracted: the same overpayment is not paid twice (commerce-mcp formula)."""
    ids, model = await overpayment_mail(over, "2,400.00")
    assert await (await over.worker("W1", model=model)).inbound(ids["message_id"]) == "parked"
    request = await over.the_request(ids["message_id"], 0)
    await over.approve(request, "fei", "sam")
    assert await over.resume(request) == "processed"
    ids2, model2 = await overpayment_mail(over, "2,400.00")
    assert await (await over.worker("W2", model=model2)).inbound(ids2["message_id"]) == "processed"
    assert await over.requests_of(ids2["message_id"]) == []
    assert len(over.mcp.write_calls) == 1  # the first refund only


async def test_a_cancelled_order_needs_info_and_the_settlement_stays_human(over: World) -> None:
    over.mcp.erp.set_order_state(SO, state(state="cancel"))
    ids, model = await overpayment_mail(over, "2,400.00")
    assert await (await over.worker("W1", model=model)).inbound(ids["message_id"]) == "processed"
    (verdict,) = await over.events(ids["ticket_id"], "sop.verdict")
    assert verdict.payload["decision"] == "needs_info" and verdict.payload["ask_for"] == ["order"]
    assert await over.requests_of(ids["message_id"]) == []
    assert over.mcp.write_calls == []
    ticket = await over.durable.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == (
        "human_review",
        "autonomy_review",
    )  # M6.3: L0, the question is held


# --- get_invoice is read for REF-01 overpayment ONLY ------------------------------------------
async def test_a_shortage_claim_never_reads_the_invoices(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    w = await World.open(tmp_path, signing_keys)
    try:
        ids, model = await w.claim_mail("1150.00")
        assert await (await w.worker("W1", model=model)).inbound(ids["message_id"]) == "parked"
        assert calls_named(w, "get_invoice") == []
    finally:
        await w.close()


async def test_a_ref01_claim_of_another_type_never_reads_the_invoices(
    tmp_path: Path, signing_keys: SigningKeys
) -> None:
    from fakes.m52b_claims_env import buyer_facts, claim_script
    from fakes.sop_env import SopScriptModel, classification_for

    w = await World.open(tmp_path, signing_keys)
    try:
        await w.mcp.wenv.claim_for(SO, eur("150.00"))
        ids = await w.durable.deliver_mail(body="Hello,\n\nPlease refund the missing pieces.\n")
        model = SopScriptModel(
            responses=[],
            classification=classification_for("refund_request"),
            script=claim_script(),
            extract_facts=buyer_facts(3, resolution="refund", claim_type="shortage"),
        )
        assert await (await w.worker("W1", model=model)).inbound(ids["message_id"]) in {
            "parked",
            "processed",
        }
        assert calls_named(w, "get_invoice") == []
    finally:
        await w.close()
