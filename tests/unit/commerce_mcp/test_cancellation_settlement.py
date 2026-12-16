# ruff: noqa: PT018
"""Deposit settlement after a cancellation (M2 gate round 2, R2; owner decision 2026-12-16).

For a CANCELLED order the amount due is the sum of its posted cancellation-fee invoices (0 for a
free cancel); any other order keeps max(total, invoiced):

    overpaid = max(0, paid - amount_due - refunded)           (all ERP facts)

A refund or credit note WITHOUT a claim is limited to `overpaid` (REF-OVERPAYMENT-EXCEEDS), needs
the normal approval token (the auto-execution allowlist is empty), and carries the reason_code
"cancellation_settlement": REQUIRED on a CANCELLED order, ValidationError on any other order.

API assumptions (the implementer must provide these):

* `InvoiceView.purpose: Literal["sale", "cancellation_fee"]` (Fake: set by `cancel_order` for the
  one fee invoice; Odoo: "cancellation_fee" iff `x_hl_fee_for_order_id` is set).
* `AuditEntry.reason_code: str | None` (the request's reason_code; also column
  `mcp.write_audit.reason_code`, migration m0004).
* `commerce_mcp.writes._overpaid(order, invoices)` keeps its signature (property test).
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from erp_gateway.models import InvoiceView, OrderDetail
from fakes.approvals13 import arrange_order, make_env
from fakes.mcp_write_env import BUYER, SO, SO_PENDING, WriteEnv, eur

DEPOSIT_SO = "SO-2026-01902"  # IN_PRODUCTION, EUR 10,000.00, deposit EUR 3,000.00 paid
FREE_SO = "SO-2026-01901"  # PENDING_DEPOSIT, EUR 1,000.00 (a free cancel)
REASON = "cancellation_settlement"
MONEY_TOOLS = ["issue_refund", "issue_credit_note"]


async def cancelled_with_fee(tmp_path: Path) -> WriteEnv:
    """DEPOSIT_SO cancelled through the tool with a supervisor token: fee EUR 1,500.00."""
    env = make_env(tmp_path)
    await arrange_order(env, DEPOSIT_SO, "IN_PRODUCTION", 5)
    await cancel(env, DEPOSIT_SO, fee_minor=150_000)
    return env


async def cancel(env: WriteEnv, so: str, *, fee_minor: int) -> None:
    key = f"K-cxl-{so}"
    hashed = {"so_no": so, "reason_code": "buyer_request"}
    args = {**hashed, "expected_version": env.order_version(so), "idempotency_key": key}
    token = env.token("cancel_order", key, so_no=so, amount=None, args=hashed)
    out = await env.ok("cancel_order", {**args, "approval_token": token})
    assert out["status"] == "CANCELLED" and out["fee"]["amount_minor"] == fee_minor, out


async def free_cancelled_with_deposit(tmp_path: Path) -> WriteEnv:
    """FREE_SO (PENDING_DEPOSIT) with a paid deposit of EUR 3,000.00, then cancelled for free."""
    env = make_env(tmp_path)
    orders: dict[str, Any] = getattr(env.erp, "_orders")  # noqa: B009
    template = orders[SO].invoices[0]
    orders[FREE_SO].invoices.append(
        type(template)(
            invoice_id="DEP-FREE",
            number="DEP-FREE",
            kind="invoice",
            amount_minor=300_000,
            paid_minor=300_000,
            invoice_date=None,
        )
    )
    await cancel(env, FREE_SO, fee_minor=0)
    return env


async def settle_call(
    env: WriteEnv,
    tool: str,
    so: str,
    minor: int,
    key: str,
    *,
    reason: str = REASON,
    roles: tuple[str, ...] = ("supervisor",),
    approver_ids: tuple[str, ...] = ("sam",),
) -> dict[str, Any]:
    amount = eur(minor)
    token = env.token(
        tool,
        key,
        so_no=so,
        amount=amount,
        reason_code=reason,
        roles=roles,
        approver_ids=approver_ids,
    )
    args = await env.credit_args(key, amount, so_no=so, token=token, reason_code=reason)
    if tool == "issue_refund":
        args["method"] = "original_method"
    return args


async def issued(env: WriteEnv, tool: str, so: str) -> list[dict[str, Any]]:
    return await (env.refunds(so) if tool == "issue_refund" else env.credit_notes(so))


def assert_overpayment_rejected(error: dict[str, Any]) -> None:
    assert error["type"] == "PolicyRejected"
    assert error["details"]["decision"] == "reject"
    assert "REF-OVERPAYMENT-EXCEEDS" in error["details"]["rule_ids"]


# --- the owner's numbers ---------------------------------------------------------------------
@pytest.mark.parametrize("tool", MONEY_TOOLS)
@pytest.mark.parametrize("minor", [10_000, 150_000], ids=["EUR100", "EUR1500"])
async def test_deposit_less_fee_can_be_settled(tmp_path: Path, tool: str, minor: int) -> None:
    env = await cancelled_with_fee(tmp_path)  # paid 3,000.00; due = fee 1,500.00; overpaid 1,500.00
    out = await env.ok(tool, await settle_call(env, tool, DEPOSIT_SO, minor, "K-settle"))
    assert out["amount"] == {"amount_minor": minor, "currency": "EUR"}
    assert [r["amount"]["amount_minor"] for r in await issued(env, tool, DEPOSIT_SO)] == [minor]


@pytest.mark.parametrize("tool", MONEY_TOOLS)
async def test_one_minor_unit_above_deposit_less_fee_is_rejected(tmp_path: Path, tool: str) -> None:
    env = await cancelled_with_fee(tmp_path)
    call = await settle_call(env, tool, DEPOSIT_SO, 150_001, "K-too-much")
    assert_overpayment_rejected(await env.err(tool, call))
    assert await issued(env, tool, DEPOSIT_SO) == []
    assert tool.replace("issue_", "create_") not in env.erp.calls
    assert await env.idem("K-too-much") is None


@pytest.mark.parametrize("tool", MONEY_TOOLS)
async def test_partial_settlements_draw_down_what_is_left(tmp_path: Path, tool: str) -> None:
    env = await cancelled_with_fee(tmp_path)
    await env.ok(tool, await settle_call(env, tool, DEPOSIT_SO, 10_000, "K-s1"))  # EUR 100.00
    assert_overpayment_rejected(  # EUR 1,400.00 is left
        await env.err(tool, await settle_call(env, tool, DEPOSIT_SO, 140_001, "K-s2"))
    )
    await env.ok(tool, await settle_call(env, tool, DEPOSIT_SO, 140_000, "K-s3"))
    assert_overpayment_rejected(
        await env.err(tool, await settle_call(env, tool, DEPOSIT_SO, 1, "K-s4"))
    )
    assert len(await issued(env, tool, DEPOSIT_SO)) == 2


async def test_refund_and_credit_note_share_the_settlement_budget(tmp_path: Path) -> None:
    env = await cancelled_with_fee(tmp_path)
    await env.ok("issue_refund", await settle_call(env, "issue_refund", DEPOSIT_SO, 100_000, "K-1"))
    call = await settle_call(env, "issue_credit_note", DEPOSIT_SO, 50_001, "K-2")
    assert_overpayment_rejected(await env.err("issue_credit_note", call))


@pytest.mark.parametrize("tool", MONEY_TOOLS)
async def test_a_free_cancellation_gives_the_whole_deposit_back(tmp_path: Path, tool: str) -> None:
    env = await free_cancelled_with_deposit(tmp_path)  # due = 0, overpaid = EUR 3,000.00
    # EUR 3,000.00 ≈ USD 3,240 is in the two-key band: finance + supervisor approve it.
    call = await settle_call(
        env,
        tool,
        FREE_SO,
        300_000,
        "K-free",
        roles=("finance", "supervisor"),
        approver_ids=("sam", "fei"),
    )
    out = await env.ok(tool, call)
    assert out["amount"] == {"amount_minor": 300_000, "currency": "EUR"}


@pytest.mark.parametrize("tool", MONEY_TOOLS)
async def test_a_free_cancellation_cannot_give_back_more_than_the_deposit(
    tmp_path: Path, tool: str
) -> None:
    env = await free_cancelled_with_deposit(tmp_path)
    call = await settle_call(env, tool, FREE_SO, 300_001, "K-free-over")
    assert_overpayment_rejected(await env.err(tool, call))
    assert await issued(env, tool, FREE_SO) == []


# --- orders that are not cancelled -----------------------------------------------------------
@pytest.mark.parametrize("tool", MONEY_TOOLS)
@pytest.mark.parametrize("reason", ["goods_damaged", REASON])
async def test_an_active_correctly_paid_order_refunds_nothing(
    tmp_path: Path, tool: str, reason: str
) -> None:
    env = WriteEnv(tmp_path)  # SO: DELIVERED, paid in full, nothing overpaid
    call = await settle_call(
        env, tool, SO, 100, "K-active", reason=reason, roles=("finance", "supervisor")
    )
    error = await env.err(tool, call)
    assert error["type"] in {"PolicyRejected", "ValidationError"}
    if error["type"] == "PolicyRejected":
        assert error["details"]["decision"] == "reject"
    assert await issued(env, tool, SO) == []
    assert tool.replace("issue_", "create_") not in env.erp.calls


@pytest.mark.parametrize("tool", MONEY_TOOLS)
async def test_an_active_order_with_a_paid_deposit_is_not_settled(
    tmp_path: Path, tool: str
) -> None:
    env = make_env(tmp_path)
    await arrange_order(env, DEPOSIT_SO, "IN_PRODUCTION", 5)  # not cancelled: deposit is due
    call = await settle_call(env, tool, DEPOSIT_SO, 100, "K-dep-active", reason="goods_damaged")
    error = await env.err(tool, call)
    assert error["type"] == "PolicyRejected" and error["details"]["decision"] == "reject"
    assert tool.replace("issue_", "create_") not in env.erp.calls


@pytest.mark.parametrize("tool", MONEY_TOOLS)
async def test_the_settlement_reason_is_refused_on_an_order_that_is_not_cancelled(
    tmp_path: Path, tool: str
) -> None:
    env = make_env(tmp_path)
    await arrange_order(env, DEPOSIT_SO, "IN_PRODUCTION", 5)
    call = await settle_call(env, tool, DEPOSIT_SO, 100, "K-reason-active")
    error = await env.err(tool, call)
    assert error["type"] == "ValidationError"
    assert tool.replace("issue_", "create_") not in env.erp.calls
    assert await env.idem("K-reason-active") is None  # refused before anything was begun


@pytest.mark.parametrize("tool", MONEY_TOOLS)
async def test_a_no_claim_refund_on_a_cancelled_order_needs_the_settlement_reason(
    tmp_path: Path, tool: str
) -> None:
    env = await cancelled_with_fee(tmp_path)
    call = await settle_call(env, tool, DEPOSIT_SO, 100, "K-no-reason", reason="goods_damaged")
    error = await env.err(tool, call)
    assert error["type"] == "ValidationError"
    assert tool.replace("issue_", "create_") not in env.erp.calls
    assert await issued(env, tool, DEPOSIT_SO) == []
    assert await env.idem("K-no-reason") is None


# --- approval and audit ----------------------------------------------------------------------
@pytest.mark.parametrize("tool", MONEY_TOOLS)
async def test_the_settlement_still_needs_a_token(tmp_path: Path, tool: str) -> None:
    env = await cancelled_with_fee(tmp_path)  # allowlist empty
    args = await env.credit_args("K-notok", eur(100), so_no=DEPOSIT_SO, reason_code=REASON)
    if tool == "issue_refund":
        args["method"] = "original_method"
    assert (await env.err(tool, args))["type"] == "Unauthorized"
    assert await issued(env, tool, DEPOSIT_SO) == []


@pytest.mark.parametrize("tool", MONEY_TOOLS)
async def test_the_audit_entry_carries_the_settlement_reason(tmp_path: Path, tool: str) -> None:
    env = await cancelled_with_fee(tmp_path)
    await env.ok(tool, await settle_call(env, tool, DEPOSIT_SO, 100, "K-audit"))
    (entry,) = [e for e in env.audit() if e.idempotency_key == "K-audit"]
    assert entry.outcome == "ok" and entry.reason_code == REASON


# --- the gateway names the fee invoice (both adapters: tests/contract) -------------------------
async def test_the_fee_invoice_is_the_only_invoice_with_the_fee_purpose(tmp_path: Path) -> None:
    env = await cancelled_with_fee(tmp_path)
    invoices = await env.erp.get_invoices(BUYER, DEPOSIT_SO)
    assert [(i.purpose, i.amount) for i in invoices if i.purpose == "cancellation_fee"] == [
        ("cancellation_fee", eur(150_000))
    ]
    assert [i.purpose for i in invoices if i.amount != eur(150_000)] == ["sale"]


async def test_a_free_cancellation_books_no_fee_invoice(tmp_path: Path) -> None:
    env = await free_cancelled_with_deposit(tmp_path)
    invoices = await env.erp.get_invoices(BUYER, FREE_SO)
    assert invoices and {i.purpose for i in invoices} == {"sale"}


async def test_an_order_that_is_not_cancelled_has_only_sale_invoices(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path)
    for so in (SO, SO_PENDING):
        assert {i.purpose for i in await env.erp.get_invoices(BUYER, so)} <= {"sale"}


# --- pure logic: the overpaid fact -------------------------------------------------------------
def _order(status: str, total: int, paid: int, refunded: int) -> OrderDetail:
    return OrderDetail.model_construct(
        status=status, currency="EUR", total=eur(total), paid=eur(paid), refunded=eur(refunded)
    )


def _invoice(kind: str, minor: int, purpose: str) -> InvoiceView:
    return InvoiceView.model_construct(kind=kind, amount=eur(minor), purpose=purpose)


@settings(max_examples=200, deadline=None)
@given(
    status=st.sampled_from(["CANCELLED", "IN_PRODUCTION", "DELIVERED", "PENDING_DEPOSIT"]),
    total=st.integers(0, 10_000_000),
    paid=st.integers(0, 10_000_000),
    refunded=st.integers(0, 10_000_000),
    sale=st.lists(st.integers(0, 5_000_000), max_size=3),
    fees=st.lists(st.integers(1, 2_000_000), max_size=2),
    credit_notes=st.lists(st.integers(1, 1_000_000), max_size=2),
)
def test_overpaid_follows_the_owner_formula(
    status: str,
    total: int,
    paid: int,
    refunded: int,
    sale: list[int],
    fees: list[int],
    credit_notes: list[int],
) -> None:
    writes = importlib.import_module("commerce_mcp.writes")
    invoices = [
        *[_invoice("invoice", m, "sale") for m in sale],
        *[_invoice("invoice", m, "cancellation_fee") for m in fees],
        *[_invoice("credit_note", m, "sale") for m in credit_notes],
    ]
    # a cancelled order owes only its fee invoices (0 for a free cancel)
    due = sum(fees) if status == "CANCELLED" else max(total, sum(sale) + sum(fees))
    expected = max(0, paid - due - refunded)
    got = writes._overpaid(_order(status, total, paid, refunded), invoices)  # pyright: ignore[reportPrivateUsage]
    assert got == eur(expected)
