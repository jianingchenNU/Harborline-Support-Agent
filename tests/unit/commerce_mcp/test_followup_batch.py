# ruff: noqa: PT018
"""M2 gate follow-up batch (owner, 2026-12-16): F2 (no-claim refund/credit is never auto, the
minimum approver is supervisor), F4 (a definitive gateway error marks the row failed only when
the ERP ledger has no row for the key), F6 (the settlement reason names no claim).

API assumptions: `Unauthorized.details["required_approvers"] == ["supervisor"]` for a no-claim
refund/credit even when the tool is on the auto-execution allowlist; `_execute` calls
`erp.lookup_idempotency(key)` before `store.fail_write(key)`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from common.errors import NotFound, Unavailable
from common.errors import ValidationError as ErpValidationError
from fakes.approvals13 import arrange_order
from fakes.mcp_write_env import BUYER, SO, WriteEnv, eur, fail_write, maybe_await

DEPOSIT_SO = "SO-2026-01902"  # IN_PRODUCTION, EUR 10,000.00, deposit EUR 3,000.00 paid
REASON = "cancellation_settlement"
MONEY = {"issue_credit_note", "issue_refund"}
SINCE = datetime.now(UTC) - timedelta(days=30)


def _env(tmp_path: Path, *, auto_execute: Any = ()) -> WriteEnv:
    """approvals13's `make_env` plus the auto-execution allowlist (it has no such parameter)."""
    from erp_gateway.fake import FakeErpAdapter
    from erp_gateway.tracking import FakeLogisticsGateway
    from fakes.approvals13 import seed_dir
    from fakes.mcp_write_env import TestClock

    clock = TestClock()
    on = clock().date() - timedelta(days=3)
    seed = seed_dir(tmp_path / "erp_approvals13", on)
    logistics = FakeLogisticsGateway.from_seed_dir(seed)
    erp = FakeErpAdapter.from_seed_dir(seed, logistics)
    return WriteEnv(
        tmp_path,
        erp=erp,
        logistics=logistics,
        clock=clock,
        delivered_on=on,
        auto_execute=auto_execute,
    )


async def cancelled_with_fee(tmp_path: Path, **kw: Any) -> WriteEnv:
    env = _env(tmp_path, **kw)
    await arrange_order(env, DEPOSIT_SO, "IN_PRODUCTION", 5)
    key = "K-cxl"
    hashed = {"so_no": DEPOSIT_SO, "reason_code": "buyer_request"}
    args = {**hashed, "expected_version": env.order_version(DEPOSIT_SO), "idempotency_key": key}
    token = env.token("cancel_order", key, so_no=DEPOSIT_SO, amount=None, args=hashed)
    await env.ok("cancel_order", {**args, "approval_token": token})
    return env


def overpay(env: WriteEnv, extra_minor: int) -> None:
    orders: dict[str, Any] = getattr(env.erp, "_orders")  # noqa: B009
    (invoice,) = [i for i in orders[SO].invoices if i.kind == "invoice"]
    invoice.paid_minor += extra_minor


async def settle_args(env: WriteEnv, key: str, *, token: str | None = None) -> dict[str, Any]:
    return await env.credit_args(
        key, eur("96.00"), so_no=DEPOSIT_SO, token=token, reason_code=REASON
    )


# --- F2: allowlisted issue_credit_note, no claim -------------------------------------------------
def settlement_env(tmp_path: Path) -> Any:
    return cancelled_with_fee(tmp_path, auto_execute={"issue_credit_note"})


async def test_an_allowlisted_settlement_without_a_token_needs_a_supervisor(
    tmp_path: Path,
) -> None:
    env = await settlement_env(tmp_path)
    error = await env.err("issue_credit_note", await settle_args(env, "K-set"))
    assert error["type"] == "Unauthorized"
    assert error["details"]["required_approvers"] == ["supervisor"]
    assert await env.credit_notes(DEPOSIT_SO) == []
    assert "create_credit_note" not in env.erp.calls
    assert await env.store.auto_approved_total(BUYER, SINCE) == []


async def test_an_allowlisted_settlement_with_a_supervisor_token_runs(tmp_path: Path) -> None:
    env = await settlement_env(tmp_path)
    token = env.token(
        "issue_credit_note", "K-set-ok", so_no=DEPOSIT_SO, amount=eur("96.00"), reason_code=REASON
    )
    out = await env.ok("issue_credit_note", await settle_args(env, "K-set-ok", token=token))
    assert out["amount"] == {"amount_minor": 9_600, "currency": "EUR"}
    row = await env.idem("K-set-ok")
    assert row is not None and row.decision == "needs_approval"
    assert await env.store.auto_approved_total(BUYER, SINCE) == []  # not an auto approval


async def test_an_allowlisted_overpayment_without_a_token_needs_a_supervisor(
    tmp_path: Path,
) -> None:
    env = WriteEnv(tmp_path, auto_execute={"issue_credit_note"})
    overpay(env, 50_000)  # EUR 500.00 overpaid on a delivered order
    args = await env.credit_args("K-over", eur("96.00"))
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Unauthorized"
    assert error["details"]["required_approvers"] == ["supervisor"]
    assert await env.credit_notes() == []


async def test_an_allowlisted_overpayment_with_a_supervisor_token_runs(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute={"issue_credit_note"})
    overpay(env, 50_000)
    token = env.token("issue_credit_note", "K-over-ok", amount=eur("96.00"))
    out = await env.ok(
        "issue_credit_note", await env.credit_args("K-over-ok", eur("96.00"), token=token)
    )
    assert out["amount"]["amount_minor"] == 9_600


async def test_a_claim_backed_small_credit_is_still_auto_when_allowlisted(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute={"issue_credit_note"})
    claim = await env.claim_for(SO, eur("96.00"))
    out = await env.ok(
        "issue_credit_note", await env.credit_args("K-claim", eur("96.00"), claim_id=claim)
    )
    assert out["amount"]["amount_minor"] == 9_600
    assert await env.store.auto_approved_total(BUYER, SINCE) == [eur("96.00")]


# --- F4: a definitive error after the ERP committed leaves the row pending ------------------------
async def credit_auto(env: WriteEnv, key: str) -> dict[str, Any]:
    claim = await env.claim_for(SO, eur("96.00"))
    return await env.credit_args(key, eur("96.00"), claim_id=claim)


async def test_notfound_after_the_erp_committed_keeps_the_row_pending_and_the_reservation(
    tmp_path: Path,
) -> None:
    env = WriteEnv(tmp_path, auto_execute=MONEY)
    args = await credit_auto(env, "K-nf")
    fail_write(env.erp, "create_credit_note", NotFound("read-back failed"), after_commit=True)
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "NotFound"
    row = await env.idem("K-nf")
    assert row is not None and row.status == "pending"  # not failed: the ledger has the write
    assert await env.store.auto_approved_total(BUYER, SINCE) == [eur("96.00")]  # still reserved
    # the retry with the same key is answered from the ERP ledger: one credit note only
    out = await env.ok("issue_credit_note", args)
    assert out["amount"]["amount_minor"] == 9_600
    assert len(await env.credit_notes()) == 1
    row = await env.idem("K-nf")
    assert row is not None and row.status == "completed"
    assert await env.store.auto_approved_total(BUYER, SINCE) == [eur("96.00")]


async def test_a_definitive_error_with_no_ledger_row_is_still_marked_failed(
    tmp_path: Path,
) -> None:
    env = WriteEnv(tmp_path, auto_execute=MONEY)
    args = await credit_auto(env, "K-nf-before")
    fail_write(env.erp, "create_credit_note", NotFound("order vanished"))  # nothing applied
    assert (await env.err("issue_credit_note", args))["type"] == "NotFound"
    row = await env.idem("K-nf-before")
    assert row is not None and row.status == "failed"
    assert await env.store.auto_approved_total(BUYER, SINCE) == []


async def test_the_ledger_is_consulted_before_the_row_is_failed(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute=MONEY)
    args = await credit_auto(env, "K-lookup")
    fail_write(env.erp, "create_credit_note", ErpValidationError("refused"))
    asked: list[str] = []
    original = env.erp.lookup_idempotency

    async def spy(key: str) -> Any:
        asked.append(key)
        return await maybe_await(original(key))

    setattr(env.erp, "lookup_idempotency", spy)  # noqa: B010
    await env.err("issue_credit_note", args)
    assert "K-lookup" in asked[-1:]
    row = await env.idem("K-lookup")
    assert row is not None and row.status == "failed"


async def test_a_failing_ledger_lookup_leaves_the_row_pending(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute=MONEY)
    args = await credit_auto(env, "K-lookup-down")
    create = env.erp.create_credit_note

    async def refuse_then_go_dark(*a: Any, **kw: Any) -> Any:
        async def down(key: str) -> Any:
            raise Unavailable("ledger unreachable", retryable=True)

        setattr(env.erp, "lookup_idempotency", down)  # noqa: B010
        setattr(env.erp, "create_credit_note", create)  # noqa: B010
        raise ErpValidationError("refused")

    setattr(env.erp, "create_credit_note", refuse_then_go_dark)  # noqa: B010
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "ValidationError"  # the caller still gets the gateway's error
    row = await env.idem("K-lookup-down")
    assert row is not None and row.status == "pending"
    assert await env.store.auto_approved_total(BUYER, SINCE) == [eur("96.00")]


# --- F6: the settlement reason names no claim ----------------------------------------------------
async def test_the_settlement_reason_with_a_claim_is_a_validation_error_on_a_cancelled_order(
    tmp_path: Path,
) -> None:
    env = await cancelled_with_fee(tmp_path)
    key, jti = "K-f6", "jti-f6-0000"
    token = env.token(
        "issue_credit_note",
        key,
        so_no=DEPOSIT_SO,
        amount=eur("96.00"),
        reason_code=REASON,
        claim_id="CLM-ANY",
        jti=jti,
    )
    args = await env.credit_args(
        key, eur("96.00"), so_no=DEPOSIT_SO, token=token, reason_code=REASON, claim_id="CLM-ANY"
    )
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "ValidationError"
    assert "claim" in error["message"].lower()
    assert not await maybe_await(env.store.is_jti_used(jti))
    assert await env.idem(key) is None
    assert "create_credit_note" not in env.erp.calls


@pytest.mark.parametrize("tool", sorted(MONEY))
async def test_the_settlement_reason_with_a_real_claim_is_a_validation_error(
    tmp_path: Path, tool: str
) -> None:
    env = WriteEnv(tmp_path)
    claim = await env.claim_for(SO, eur("96.00"))
    key, jti = f"K-f6-{tool}", f"jti-f6-{tool}"
    token = env.token(tool, key, amount=eur("96.00"), reason_code=REASON, claim_id=claim, jti=jti)
    args = await env.credit_args(key, eur("96.00"), token=token, reason_code=REASON, claim_id=claim)
    if tool == "issue_refund":
        args["method"] = "original_method"
    error = await env.err(tool, args)
    assert error["type"] == "ValidationError"
    assert not await maybe_await(env.store.is_jti_used(jti))
    assert await env.idem(key) is None
    assert tool.replace("issue_", "create_") not in env.erp.calls
