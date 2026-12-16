"""Refunds and credit notes without a claim are overpayment refunds (M2.3 review fix 2).

The eligible amount comes from the ERP only:
    overpaid = max(0, paid - max(order.total, sum(invoices)) - refunded)
and a request above it is PolicyRejected (decision "reject"). A correctly paid order has
overpaid == 0; a deposit (paid < total, nothing invoiced) is not an overpayment; a refund
already issued reduces what is left, so the same overpayment cannot be paid twice.

Arranging an overpayment: the fake has no builder for it, so the tests add the extra payment to
the order's invoice (`paid_minor`), the way a late bank transfer would show up."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fakes.mcp_write_env import SO, SO_PENDING, WriteEnv, eur, money_json

TOOLS = ["issue_refund", "issue_credit_note"]
SUPERVISOR_BAND = 115_000  # EUR 1,150.00 = USD 1,242: a supervisor approves
AUTO_BAND = 5_000  # EUR 50.00 = USD 54: auto-approved


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path)


def overpay(env: WriteEnv, extra_minor: int, so_no: str = SO) -> None:
    orders: dict[str, Any] = getattr(env.erp, "_orders")  # noqa: B009
    (invoice,) = [i for i in orders[so_no].invoices if i.kind == "invoice"]
    invoice.paid_minor += extra_minor


def add_deposit(env: WriteEnv, paid_minor: int, so_no: str = SO_PENDING) -> None:
    """A deposit paid before any invoice: the order total is EUR 1,000.00."""
    orders: dict[str, Any] = getattr(env.erp, "_orders")  # noqa: B009
    template = orders[SO].invoices[0]
    deposit = type(template)(
        invoice_id="DEP-1",
        number="DEP-1",
        kind="invoice",
        amount_minor=0,
        paid_minor=paid_minor,
        invoice_date=None,
    )
    orders[so_no].invoices.append(deposit)


async def request(
    env: WriteEnv,
    tool: str,
    key: str,
    minor: int,
    *,
    so_no: str = SO,
    roles: tuple[str, ...] = ("supervisor",),
    token: bool = True,
    **extra: Any,
) -> dict[str, Any]:
    """Call `tool` without a claim; the token (if any) is minted for the order's current version."""
    amount = eur(minor)
    tok = env.token(tool, key, so_no=so_no, amount=amount, roles=roles) if token else None
    args = await (
        env.refund_args(key, amount, so_no=so_no, token=tok)
        if tool == "issue_refund"
        else env.credit_args(key, amount, so_no=so_no, token=tok)
    )
    return {**args, **extra}


async def issued(env: WriteEnv, tool: str) -> list[dict[str, Any]]:
    return await (env.refunds() if tool == "issue_refund" else env.credit_notes())


def assert_rejected(error: dict[str, Any]) -> None:
    assert error["type"] == "PolicyRejected"
    assert error["details"]["decision"] == "reject"


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("minor", [1, 5_000, 1_840_000], ids=["1c", "EUR50", "whole-paid"])
async def test_correctly_paid_order_has_nothing_to_refund(
    env: WriteEnv, tool: str, minor: int
) -> None:
    # paid == total == invoiced == EUR 18,400, refunded 0; even a finance+supervisor token
    # cannot make a refund without a claim eligible
    key = f"K-paid-{minor}"
    call = await request(env, tool, key, minor, roles=("finance", "supervisor"))
    assert_rejected(await env.err(tool, call))
    assert await issued(env, tool) == []
    assert tool.replace("issue_", "create_") not in env.erp.calls
    assert await env.idem(key) is None


@pytest.mark.parametrize("tool", TOOLS)
async def test_no_token_and_no_overpayment_is_rejected_not_executed(
    env: WriteEnv, tool: str
) -> None:
    call = await request(env, tool, "K-notok", AUTO_BAND, token=False)
    error = await env.err(tool, call)
    assert error["type"] in {"PolicyRejected", "Unauthorized"}
    if error["type"] == "PolicyRejected":
        assert error["details"]["decision"] == "reject"
    assert await issued(env, tool) == []


@pytest.mark.parametrize("tool", TOOLS)
async def test_forged_facts_do_not_change_the_eligible_amount(env: WriteEnv, tool: str) -> None:
    forged = {
        "paid_amount": money_json(eur(99_999_999)),
        "affected_lines_value": money_json(eur(99_999_999)),
        "claim_type": "damage",
        "overpaid": money_json(eur(99_999_999)),
    }
    call = await request(env, tool, "K-forged", 115_000, **forged)
    error = await env.err(tool, call)
    assert error["type"] in {"ValidationError", "PolicyRejected"}
    if error["type"] == "PolicyRejected":
        assert error["details"]["decision"] == "reject"
    assert await issued(env, tool) == []
    # and with the extras stripped it is still rejected: the ERP says nothing is overpaid
    clean = await request(env, tool, "K-forged-2", 115_000)
    assert_rejected(await env.err(tool, clean))


@pytest.mark.parametrize("tool", TOOLS)
async def test_deposit_order_is_not_overpaid(env: WriteEnv, tool: str) -> None:
    add_deposit(env, 30_000)  # paid EUR 300 of EUR 1,000, nothing invoiced
    order = await env.ok("get_order", {"ref": SO_PENDING})
    assert order["paid"] == money_json(eur(30_000))
    for minor in (1, 30_000, 100_000):
        call = await request(env, tool, f"K-dep-{minor}", minor, so_no=SO_PENDING)
        assert_rejected(await env.err(tool, call))
    assert tool.replace("issue_", "create_") not in env.erp.calls


@pytest.mark.parametrize("tool", TOOLS)
async def test_refund_up_to_the_overpaid_amount_executes(env: WriteEnv, tool: str) -> None:
    overpay(env, SUPERVISOR_BAND)  # paid EUR 19,550 against EUR 18,400 invoiced
    call = await request(env, tool, "K-over-ok", SUPERVISOR_BAND)
    out = await env.ok(tool, call)
    assert out["amount"] == money_json(eur(SUPERVISOR_BAND))
    assert [r["amount"] for r in await issued(env, tool)] == [money_json(eur(SUPERVISOR_BAND))]


@pytest.mark.parametrize("tool", TOOLS)
async def test_one_minor_unit_above_the_overpaid_amount_is_rejected(
    env: WriteEnv, tool: str
) -> None:
    overpay(env, SUPERVISOR_BAND)
    call = await request(env, tool, "K-over-1", SUPERVISOR_BAND + 1)
    assert_rejected(await env.err(tool, call))
    assert await issued(env, tool) == []
    assert tool.replace("issue_", "create_") not in env.erp.calls


@pytest.mark.parametrize("tool", TOOLS)
async def test_small_overpayment_needs_a_supervisor_even_when_allowlisted(
    tmp_path: Path, tool: str
) -> None:
    """Owner decision F2 (2026-12-16): a refund/credit without a claim is never auto_approve;
    the minimum approver is a supervisor, even in the USD 200 band and with the tool allowlisted
    (was: token-free under G9)."""
    env = WriteEnv(tmp_path, auto_execute=TOOLS)
    overpay(env, AUTO_BAND)
    error = await env.err(tool, await request(env, tool, "K-auto", AUTO_BAND, token=False))
    assert error["type"] == "Unauthorized"
    assert error["details"]["required_approvers"] == ["supervisor"]
    assert await issued(env, tool) == []
    out = await env.ok(tool, await request(env, tool, "K-auto-sup", AUTO_BAND))
    assert out["amount"] == money_json(eur(AUTO_BAND))
    over = await request(env, tool, "K-auto-2", 1)
    assert_rejected(await env.err(tool, over))  # nothing left to refund


@pytest.mark.parametrize("tool", TOOLS)
async def test_the_same_overpayment_cannot_be_paid_twice(env: WriteEnv, tool: str) -> None:
    overpay(env, SUPERVISOR_BAND)
    await env.ok(tool, await request(env, tool, "K-first", SUPERVISOR_BAND))
    second = await request(env, tool, "K-second", 1)
    assert_rejected(await env.err(tool, second))
    assert len(await issued(env, tool)) == 1


@pytest.mark.parametrize("tool", TOOLS)
async def test_partial_refunds_draw_down_the_overpaid_amount(env: WriteEnv, tool: str) -> None:
    overpay(env, SUPERVISOR_BAND)
    await env.ok(tool, await request(env, tool, "K-part-1", 100_000))
    assert_rejected(await env.err(tool, await request(env, tool, "K-part-2", 15_001)))
    await env.ok(tool, await request(env, tool, "K-part-3", 15_000))
    assert_rejected(await env.err(tool, await request(env, tool, "K-part-4", 1)))
    assert len(await issued(env, tool)) == 2


async def test_refund_then_credit_note_share_the_same_overpaid_amount(env: WriteEnv) -> None:
    overpay(env, SUPERVISOR_BAND)
    await env.ok("issue_refund", await request(env, "issue_refund", "K-mix-1", 100_000))
    assert_rejected(
        await env.err(
            "issue_credit_note", await request(env, "issue_credit_note", "K-mix-2", 15_001)
        )
    )
