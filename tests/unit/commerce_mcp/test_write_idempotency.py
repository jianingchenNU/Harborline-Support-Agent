# ruff: noqa: PT018
"""commerce-mcp write tools: CHECK ORDER (idempotency before version before token) and
cross-system atomicity between the mcp store (token jti + pending key) and the ERP ledger.

Check order (design m23, owner-approved): (1) schema + ownership, (2) idempotency (mcp row,
then the ERP ledger), (3) entity lock, (4) version, (5) policy, (6) token, (7) invariants,
(8) begin_write (pending row + jti, one transaction, committed BEFORE the ERP call), (9) ERP
write with the SAME key, (10) complete_write, (11) audit."""

from __future__ import annotations

from pathlib import Path

import pytest

from common.errors import Unavailable
from fakes.mcp_write_env import SO, SO_2, WriteEnv, eur, fail_write, money_json


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    # G9: token-free runs of the auto band need the tools on the auto-execution allowlist
    return WriteEnv(tmp_path, auto_execute={"issue_credit_note", "issue_refund"})


async def _credit_1150(env: WriteEnv, key: str, *, version: str | None = None) -> dict[str, object]:
    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", key, amount=eur("1150.00"), claim_id=claim_id)
    args = await env.credit_args(
        key, eur("1150.00"), version=version, token=token, claim_id=claim_id
    )
    return await env.ok("issue_credit_note", args)


# --- idempotency comes before the version and the token ----
@pytest.mark.parametrize("with_token", [True, False], ids=["token", "auto_band"])
async def test_retry_after_the_version_moved_returns_the_original_result(
    env: WriteEnv, with_token: bool
) -> None:
    amount = eur("1150.00") if with_token else eur("96.00")
    version = await env.version()
    claim_id = await env.claim_for(SO, amount)
    token = (
        env.token("issue_credit_note", "K-1", amount=amount, claim_id=claim_id)
        if with_token
        else None
    )
    args = await env.credit_args("K-1", amount, version=version, token=token, claim_id=claim_id)
    original = await env.ok("issue_credit_note", args)

    # another write in between moves the order version
    between = await env.claim_for(SO, eur("96.00"))
    await env.ok(
        "issue_credit_note", await env.credit_args("K-between", eur("96.00"), claim_id=between)
    )
    assert await env.version() != version

    again = await env.ok("issue_credit_note", args)  # same key, same args, stale version
    assert again == original  # no Conflict, no Unauthorized (the token is long used)
    notes = await env.credit_notes()
    assert len(notes) == 2  # the original and the one in between; the retry added nothing


async def test_same_key_with_a_different_payload_is_a_key_reuse(env: WriteEnv) -> None:
    claim_id = await env.claim_for(SO, eur("97.00"))
    await env.ok(
        "issue_credit_note", await env.credit_args("K-reuse", eur("96.00"), claim_id=claim_id)
    )
    other = await env.credit_args("K-reuse", eur("97.00"), claim_id=claim_id)
    error = await env.err("issue_credit_note", other)
    assert error["type"] == "ValidationError"
    assert "idempotency_key_reuse" in error["message"] or "idempotency_key_reuse" in str(
        error["details"]
    )
    assert len(await env.credit_notes()) == 1


async def test_same_key_on_a_different_tool_is_a_key_reuse(env: WriteEnv) -> None:
    claim_id = await env.claim_for(SO, eur("96.00"))
    await env.ok(
        "issue_credit_note", await env.credit_args("K-tool", eur("96.00"), claim_id=claim_id)
    )
    error = await env.err(
        "issue_refund", await env.refund_args("K-tool", eur("96.00"), claim_id=claim_id)
    )
    assert error["type"] == "ValidationError"
    assert len(await env.refunds()) == 1


async def test_stale_version_with_a_new_key_conflicts_and_does_not_burn_the_token(
    env: WriteEnv,
) -> None:
    stale = await env.version()
    first = await env.claim_for(SO, eur("96.00"))
    await env.ok(
        "issue_credit_note", await env.credit_args("K-first", eur("96.00"), claim_id=first)
    )
    current = await env.version()
    assert current != stale

    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-new", amount=eur("1150.00"), claim_id=claim_id)
    args = await env.credit_args(
        "K-new", eur("1150.00"), version=stale, token=token, claim_id=claim_id
    )
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Conflict"
    assert error["details"]["current_version"] == current
    assert len(await env.credit_notes()) == 1  # nothing written
    assert await env.idem("K-new") is None  # no pending row
    # the token was not burned: the same call with the right version succeeds
    out = await env.ok("issue_credit_note", {**args, "expected_version": current})
    assert out["amount"] == money_json(eur("1150.00"))
    assert len(await env.credit_notes()) == 2


# --- cross-system atomicity ----
async def test_gateway_failure_leaves_a_pending_row_and_a_burned_token(env: WriteEnv) -> None:
    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-fail", amount=eur("1150.00"), claim_id=claim_id)
    args = await env.credit_args("K-fail", eur("1150.00"), token=token, claim_id=claim_id)
    fail_write(env.erp, "create_credit_note", Unavailable("erp timeout", retryable=True))

    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Unavailable"
    row = await env.idem("K-fail")
    assert row is not None and row.status == "pending"  # committed before the ERP call
    assert await env.credit_notes() == []  # nothing written in the ERP
    assert await env.erp.lookup_idempotency("K-fail") is None

    # the token's jti was burned with the pending row: after the pending window the retry is
    # treated as "not applied", reaches the token step and finds it spent. A new approval is
    # needed (design: "never silently re-arm a spent approval").
    env.clock.advance(120)
    again = await env.err("issue_credit_note", args)
    assert again["type"] == "Unauthorized"
    assert "token already used" in again["message"]
    assert await env.credit_notes() == []
    assert await env.erp.lookup_idempotency("K-fail") is None


async def test_young_pending_row_is_reported_as_in_progress(env: WriteEnv) -> None:
    # Design-derived (not in the owner's list): inside PENDING_TIMEOUT (30 s) a pending row whose
    # ERP ledger entry is missing means "another call may still be running".
    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-young", amount=eur("1150.00"), claim_id=claim_id)
    args = await env.credit_args("K-young", eur("1150.00"), token=token, claim_id=claim_id)
    fail_write(env.erp, "create_credit_note", Unavailable("erp timeout", retryable=True))
    await env.err("issue_credit_note", args)

    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Conflict"
    assert error["retryable"] is True
    assert "in progress" in error["message"]


async def test_timeout_after_the_erp_committed_is_recovered_from_the_erp_ledger(
    env: WriteEnv,
) -> None:
    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-late", amount=eur("1150.00"), claim_id=claim_id)
    args = await env.credit_args("K-late", eur("1150.00"), token=token, claim_id=claim_id)
    fail_write(
        env.erp, "create_credit_note", Unavailable("erp timeout", retryable=True), after_commit=True
    )

    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Unavailable"
    row = await env.idem("K-late")
    assert row is not None and row.status == "pending"
    assert len(await env.credit_notes()) == 1  # the ERP did apply it

    out = await env.ok("issue_credit_note", args)  # same key + same (spent) token
    (note,) = await env.credit_notes()
    assert out["credit_note_id"] == note["refund_id"]
    assert out["amount"] == money_json(eur("1150.00"))
    row = await env.idem("K-late")
    assert row is not None and row.status == "completed"
    assert len(await env.credit_notes()) == 1  # still exactly one


async def test_replaying_a_used_token_with_a_new_key_is_unauthorized(env: WriteEnv) -> None:
    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-orig", amount=eur("1150.00"), claim_id=claim_id)
    await env.ok(
        "issue_credit_note",
        await env.credit_args("K-orig", eur("1150.00"), token=token, claim_id=claim_id),
    )
    replay = await env.credit_args("K-replay", eur("1150.00"), token=token, claim_id=claim_id)
    error = await env.err("issue_credit_note", replay)
    # order: signature, expiry, jti used, then scope: the replay is reported as a replay
    assert error["type"] == "Unauthorized"
    assert "token already used" in error["message"]
    assert len(await env.credit_notes()) == 1


async def test_lost_mcp_database_is_recovered_from_the_erp_ledger(env: WriteEnv) -> None:
    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-lost", amount=eur("1150.00"), claim_id=claim_id)
    args = await env.credit_args("K-lost", eur("1150.00"), token=token, claim_id=claim_id)
    original = await env.ok("issue_credit_note", args)

    env.restart_with_new_store()  # the mcp schema is gone: no idempotency row, no jti
    assert await env.idem("K-lost") is None
    again = await env.ok("issue_credit_note", args)
    assert again == original
    assert len(await env.credit_notes()) == 1
    row = await env.idem("K-lost")
    assert row is not None and row.status == "completed"  # the row was rebuilt from the ledger


async def test_other_orders_are_untouched_by_a_failed_write(env: WriteEnv) -> None:
    fail_write(env.erp, "create_credit_note", Unavailable("erp timeout", retryable=True))
    claim_id = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-x", amount=eur("1150.00"), claim_id=claim_id)
    await env.err(
        "issue_credit_note",
        await env.credit_args("K-x", eur("1150.00"), token=token, claim_id=claim_id),
    )
    # a different order on the same buyer is not blocked by the pending row
    other = await env.claim_for(SO_2, eur("96.00"))
    out = await env.ok(
        "issue_credit_note",
        await env.credit_args("K-y", eur("96.00"), so_no=SO_2, claim_id=other),
    )
    assert out["amount"] == money_json(eur("96.00"))
    assert SO != SO_2
