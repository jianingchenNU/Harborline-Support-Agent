# ruff: noqa: PT018
"""The credit-note default is advisory (M5.2b; owner ruling 2 of 2026-12-18).

Quoted ruling (tasks.md M5.2b note): "at USD 500 or more the SOP proposes what the buyer asked
for (refund or credit note), a credit note when they did not say; the credit-note default is
advisory at SOP level - an approved `issue_refund` below USD 500 is not refused by commerce-mcp
because of it (test)."

claims_refunds 2026.12.4 states `resolution: credit_note` below USD 500, but commerce-mcp reads
the verdict's decision and approvers only: it never compares the tool called with the verdict's
resolution. These tests pin that: a refund approved by a supervisor on a claim below USD 500
executes, and without a token it is refused for the missing approval, not for the resolution.

Harness: tests/fakes/mcp_write_env.py (order SO-2026-01842, EUR, 1 EUR = 1.08 USD).
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from fakes.mcp_write_env import SO, TABLE_SKU, WriteEnv, eur, money_json

# 9 x EUR 50.00 = EUR 450.00 = USD 486.00 (below USD 500; above the USD 200 auto band)
SMALL = "450.00"


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path)


async def small_claim(env: WriteEnv) -> str:
    return await env.claim_for(SO, eur(SMALL), sku=TABLE_SKU)


async def test_the_verdict_for_the_claim_states_a_credit_note_resolution(env: WriteEnv) -> None:
    # sanity of the premise: the engine's own verdict says credit_note for this claim
    from policy import default_registry
    from policy.facts import ClaimsRefundsFacts

    facts = ClaimsRefundsFacts(
        claim_type="shortage",
        order_status="DELIVERED",
        delivered_at=env.delivered_on,
        reported_at=env.delivered_on + timedelta(days=3),
        evidence_photos_count=0,
        requested_amount=eur(SMALL),
        affected_lines_value=eur(SMALL),
        paid_amount=eur("18400.00"),
        already_refunded_or_credited=eur(0),
        auto_approved_last_30d=eur(0),
        buyer_flags=[],
        sender_verified=True,
        fx_to_usd=Decimal("1.08"),
    )
    verdict = default_registry().evaluate("claims_refunds", facts)
    assert verdict.resolution == "credit_note" and verdict.approvers == {"supervisor"}


async def test_an_approved_refund_below_usd_500_is_not_refused_for_the_default(
    env: WriteEnv,
) -> None:
    claim_id = await small_claim(env)
    token = env.token("issue_refund", "K-small", amount=eur(SMALL), claim_id=claim_id)
    args = await env.refund_args("K-small", eur(SMALL), token=token, claim_id=claim_id)
    out = await env.ok("issue_refund", args)
    assert out["amount"] == money_json(eur(SMALL))
    assert [r["amount"] for r in await env.refunds()] == [money_json(eur(SMALL))]


async def test_an_approved_credit_note_below_usd_500_executes_too(env: WriteEnv) -> None:
    claim_id = await small_claim(env)
    token = env.token("issue_credit_note", "K-small-cn", amount=eur(SMALL), claim_id=claim_id)
    args = await env.credit_args("K-small-cn", eur(SMALL), token=token, claim_id=claim_id)
    out = await env.ok("issue_credit_note", args)
    assert out["amount"] == money_json(eur(SMALL))


async def test_an_approved_refund_replays_to_the_same_result(env: WriteEnv) -> None:
    claim_id = await small_claim(env)
    token = env.token("issue_refund", "K-small-2", amount=eur(SMALL), claim_id=claim_id)
    args = await env.refund_args("K-small-2", eur(SMALL), token=token, claim_id=claim_id)
    first = await env.ok("issue_refund", args)
    assert await env.ok("issue_refund", args) == first
    assert len(await env.refunds()) == 1


async def test_without_a_token_the_refund_is_refused_for_the_missing_approval(
    env: WriteEnv,
) -> None:
    claim_id = await small_claim(env)
    args = await env.refund_args("K-small-3", eur(SMALL), claim_id=claim_id)
    error = await env.err("issue_refund", args)
    assert error["type"] == "Unauthorized"  # the empty allowlist: a token is always required
    assert error["details"]["required_approvers"] == ["supervisor"]
    assert "credit" not in error["message"].lower()  # the default is not the reason
    assert await env.refunds() == []


async def test_a_refund_of_a_claim_of_exactly_the_boundary_behaves_alike(env: WriteEnv) -> None:
    # USD 540 (EUR 500.00): at or above USD 500 no default applies; same approval path
    claim_id = await env.claim_for(SO, eur("500.00"), sku=TABLE_SKU)
    token = env.token("issue_refund", "K-540", amount=eur("500.00"), claim_id=claim_id)
    args = await env.refund_args("K-540", eur("500.00"), token=token, claim_id=claim_id)
    out = await env.ok("issue_refund", args)
    assert out["amount"] == money_json(eur("500.00"))
