# ruff: noqa: PT018
"""A claim is paid out once (M2 gate round 2, R1; second gate reviewer's repro).

The claim quantity cap counts every claim that is not rejected (draft, submitted, approved,
resolved): a resolved claim keeps its units, so the same units cannot be claimed and paid again.
Payouts on a rejected claim are refused (the policy rejects; the ERP's ValidationError "claim is
rejected" is the backstop, tests/contract). Staff set a claim's state in the ERP: the tests do it
through tests/fakes/erp_claims.py."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fakes.erp_claims import set_claim_state
from fakes.mcp_write_env import EVIDENCE, MUG_SKU, SO, WriteEnv, eur

TOOLS = ["issue_credit_note", "issue_refund"]
QTY_MSG = "claim quantity exceeds the ordered quantity"


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path)


async def pay(env: WriteEnv, tool: str, key: str, amount: str, claim_id: str) -> dict[str, Any]:
    money = eur(amount)
    token = env.token(tool, key, amount=money, claim_id=claim_id)
    args = await env.credit_args(key, money, claim_id=claim_id, token=token)
    if tool == "issue_refund":
        args["method"] = "original_method"
    return args


def new_claim_args(key: str, qty: int) -> dict[str, Any]:
    return {
        "so_no": SO,
        "type": "shortage",
        "lines": [{"sku": MUG_SKU, "qty_affected": qty}],
        "description": "Cartons arrived short",
        "evidence_uris": EVIDENCE,
        "idempotency_key": key,
    }


@pytest.mark.parametrize("state", ["resolved", "approved", "submitted", "draft"])
async def test_a_paid_claim_keeps_its_units_whatever_its_state(env: WriteEnv, state: str) -> None:
    claim = await env.claim_for(SO, eur("800.00"), sku=MUG_SKU)  # all 100 mugs, EUR 800.00
    await env.ok("issue_credit_note", await pay(env, "issue_credit_note", "K-1", "800.00", claim))
    await set_claim_state(env.erp, SO, claim, state)
    error = await env.err("create_claim", new_claim_args("K-again", 1))
    assert error["type"] == "ValidationError" and QTY_MSG in error["message"]
    assert [c.claim_id for c in await env.erp.get_claims(env.buyer, SO)] == [claim]


async def test_the_second_claim_is_not_paid_out_again(env: WriteEnv) -> None:
    """The repro: resolve a paid claim, claim the same units again, be paid a second time."""
    first = await env.claim_for(SO, eur("800.00"), sku=MUG_SKU)
    await env.ok("issue_credit_note", await pay(env, "issue_credit_note", "K-1", "800.00", first))
    await set_claim_state(env.erp, SO, first, "resolved")
    await env.err("create_claim", new_claim_args("K-2", 100))  # refused at the claim
    assert len(await env.credit_notes()) == 1
    paid = sum(r["amount"]["amount_minor"] for r in await env.credit_notes())
    assert paid == 80_000  # the line's value, once


async def test_a_rejected_claim_gives_its_units_back(env: WriteEnv) -> None:
    claim = await env.claim_for(SO, eur("800.00"), sku=MUG_SKU)
    await set_claim_state(env.erp, SO, claim, "rejected")
    await env.ok("create_claim", new_claim_args("K-after-reject", 100))


@pytest.mark.parametrize("tool", TOOLS)
async def test_no_payout_on_a_rejected_claim(env: WriteEnv, tool: str) -> None:
    claim = await env.claim_for(SO, eur("96.00"))
    await set_claim_state(env.erp, SO, claim, "rejected")
    error = await env.err(tool, await pay(env, tool, "K-rej", "96.00", claim))
    assert error["type"] in {"PolicyRejected", "ValidationError"}
    if error["type"] == "PolicyRejected":
        assert error["details"]["decision"] == "reject"
    assert tool.replace("issue_", "create_") not in env.erp.calls
    assert await env.credit_notes() == [] and await env.refunds() == []
    assert await env.idem("K-rej") is None


@pytest.mark.parametrize("tool", TOOLS)
async def test_a_resolved_claim_is_still_capped_by_its_value(env: WriteEnv, tool: str) -> None:
    claim = await env.claim_for(SO, eur("96.00"))  # 12 mugs
    await env.ok(tool, await pay(env, tool, "K-p1", "96.00", claim))
    await set_claim_state(env.erp, SO, claim, "resolved")
    error = await env.err(tool, await pay(env, tool, "K-p2", "0.01", claim))
    assert error["type"] in {"PolicyRejected", "ValidationError"}
