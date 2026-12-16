# ruff: noqa: PT018
"""M2 gate round 2 in commerce-mcp, memory store: R3 (no re-entrant lock), R5 (cancel with no
policy fee is refused before the token is burned), R6 (a definitive ERP refusal releases the
write), R7 (complete_write only from pending).

API assumptions (the implementer must provide these):

* R6: `IdemRecord.status` gains "failed" (`IdemStatus`; Postgres check constraint, migration
  m0004). A write whose ERP call fails DEFINITIVELY (ValidationError, PolicyRejected, NotFound,
  Conflict from the gateway; NOT Unavailable/timeout) marks its row "failed": it stops reserving
  the 30-day auto cap; the jti stays burned; the same idempotency_key may be retried with a NEW
  token (or no token when allowlisted); the old token stays refused.
* R7: `complete_write(key, result, audit=entry)` updates only a row that is "pending" and
  inserts the audit entry only if it did (a second completion neither raises nor audits again).
* `AuditEntry.reason_code` has a default (None).
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from common.errors import Conflict, HarborlineError, NotFound, PolicyRejected, Unavailable
from common.errors import ValidationError as ErpValidationError
from fakes.mcp_write_env import BUYER, SO, SO_PROD, WriteEnv, eur, fail_write

MONEY = {"issue_credit_note", "issue_refund"}
SINCE = datetime(2000, 1, 1, tzinfo=UTC)


def store_mod() -> Any:
    return importlib.import_module("commerce_mcp.store")


# =============================== R3: no re-entrant lock =====================================
async def test_a_legacy_unaudited_row_found_under_the_lock_does_not_hang(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute=MONEY)
    claim = await env.claim_for(SO, eur("96.00"))
    args = await env.credit_args("K-legacy-lock", eur("96.00"), claim_id=claim)
    original = await env.ok("issue_credit_note", args)
    env.store.audit.clear()  # completed before audit and completion were atomic

    # The row appears between the unlocked check and the check under the lock: the first look
    # at the store and at the ERP ledger finds nothing, the second (under the lock) finds it.
    real_get = env.store.get_idempotency
    real_lookup = env.erp.lookup_idempotency
    misses = {"store": 1, "erp": 1}

    async def get_once_missing(key: str) -> Any:
        if misses["store"] > 0 and key == "K-legacy-lock":
            misses["store"] -= 1
            return None
        return await real_get(key)

    async def lookup_once_missing(key: str) -> Any:
        if misses["erp"] > 0 and key == "K-legacy-lock":
            misses["erp"] -= 1
            return None
        return await real_lookup(key)

    env.store.get_idempotency = get_once_missing
    env.erp.lookup_idempotency = lookup_once_missing
    async with asyncio.timeout(10):  # the old code waits for a lock it already holds
        assert await env.ok("issue_credit_note", args) == original
    entries = [e for e in env.audit() if e.idempotency_key == "K-legacy-lock"]
    assert len(entries) == 1 and entries[0].outcome == "ok"


# ===================== R5: no fee computed -> refused before the token =========================
class _NoFee:
    """A registry whose cancellation verdict carries no computed fee."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def evaluate(self, policy_id: str, facts: Any) -> Any:
        verdict = self._inner.evaluate(policy_id, facts)
        return (
            verdict.model_copy(update={"computed": {}}) if policy_id == "cancellation" else verdict
        )

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


async def test_a_cancellation_without_a_computed_fee_does_not_burn_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = importlib.import_module("policy")
    real = policy.default_registry
    monkeypatch.setattr(policy, "default_registry", lambda: _NoFee(real()))
    env = WriteEnv(tmp_path)
    key = "K-nofee"
    hashed = {"so_no": SO_PROD, "reason_code": "buyer_request"}
    token = env.token("cancel_order", key, so_no=SO_PROD, amount=None, args=hashed, jti="jti-nofee")
    args = {
        **hashed,
        "expected_version": await env.version(SO_PROD),
        "idempotency_key": key,
        "approval_token": token,
    }
    error = await env.err("cancel_order", args)
    assert error["type"] == "PolicyRejected" and "no fee" in error["message"]
    assert not await env.store.is_jti_used("jti-nofee")  # still usable
    assert await env.idem(key) is None  # no pending row either
    assert "cancel_order" not in env.erp.calls


# ================== R6: a definitive ERP refusal releases the write ============================
DEFINITIVE: list[Callable[[], HarborlineError]] = [
    lambda: ErpValidationError("claim payout exceeds claim value"),
    lambda: PolicyRejected("refused by the ERP"),
    lambda: NotFound("order not found"),
    lambda: Conflict("order changed"),
]


async def credit(
    env: WriteEnv, key: str, *, jti: str | None, token: bool = True, claim: str | None = None
) -> tuple[dict[str, Any], str | None]:
    amount = eur("96.00")
    claim_id = claim or await env.claim_for(SO, amount)
    tok = env.token("issue_credit_note", key, amount=amount, claim_id=claim_id, jti=jti)
    args = await env.credit_args(key, amount, claim_id=claim_id, token=tok if token else None)
    return args, claim_id


@pytest.mark.parametrize(
    "make_error", DEFINITIVE, ids=["validation", "policy", "notfound", "conflict"]
)
async def test_a_definitive_erp_refusal_marks_the_row_failed_and_burns_the_token(
    tmp_path: Path, make_error: Callable[[], HarborlineError]
) -> None:
    env = WriteEnv(tmp_path)
    args, claim = await credit(env, "K-fail", jti="jti-1")
    fail_write(env.erp, "create_credit_note", make_error())
    error = await env.err("issue_credit_note", args)
    assert error["type"] == make_error().type
    row = await env.idem("K-fail")
    assert row is not None and row.status == "failed" and row.result is None
    assert await env.store.is_jti_used("jti-1")  # burned
    assert await env.credit_notes() == []
    # the same key with the SAME (spent) token stays refused ...
    assert (await env.err("issue_credit_note", args))["type"] == "Unauthorized"
    # ... and with a NEW token it is retried and runs
    retry, _ = await credit(env, "K-fail", jti="jti-2", claim=claim)
    out = await env.ok("issue_credit_note", retry)
    assert out["amount"]["amount_minor"] == 9_600
    row = await env.idem("K-fail")
    assert row is not None and row.status == "completed"
    assert len(await env.credit_notes()) == 1


async def test_a_failed_write_releases_the_auto_approval_reservation(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute=MONEY)
    args, _ = await credit(env, "K-auto-fail", jti=None, token=False)
    fail_write(env.erp, "create_credit_note", ErpValidationError("refused"))
    await env.err("issue_credit_note", args)
    row = await env.idem("K-auto-fail")
    assert row is not None and row.status == "failed"
    assert await env.store.auto_approved_total(BUYER, SINCE) == []  # nothing reserved
    assert (await env.ok("issue_credit_note", args))["amount"]["amount_minor"] == 9_600
    assert await env.store.auto_approved_total(BUYER, SINCE) == [eur("96.00")]


async def test_a_timeout_is_not_definitive_the_row_stays_pending(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute=MONEY)
    args, _ = await credit(env, "K-timeout", jti=None, token=False)
    fail_write(env.erp, "create_credit_note", Unavailable("erp timeout", retryable=True))
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Unavailable" and error["retryable"] is True
    row = await env.idem("K-timeout")
    assert row is not None and row.status == "pending"
    assert await env.store.auto_approved_total(BUYER, SINCE) == [eur("96.00")]  # still reserved


async def test_a_failed_row_does_not_free_the_key_for_another_payload(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path)
    args, claim = await credit(env, "K-fail-reuse", jti="jti-a")
    fail_write(env.erp, "create_credit_note", ErpValidationError("refused"))
    await env.err("issue_credit_note", args)
    other = eur("50.00")
    tok = env.token("issue_credit_note", "K-fail-reuse", amount=other, claim_id=claim, jti="jti-b")
    changed = await env.credit_args("K-fail-reuse", other, claim_id=claim, token=tok)
    assert (await env.err("issue_credit_note", changed))["type"] == "ValidationError"


# ===================== R7: complete_write only from pending ====================================
def audit_entry(key: str, **over: Any) -> Any:
    base: dict[str, Any] = {
        "at": datetime.now(UTC),
        "tool": "issue_credit_note",
        "tier": "R3",
        "acting_buyer_id": BUYER,
        "ticket_id": "T-1",
        "idempotency_key": key,
        "entity_type": "sale.order",
        "entity_id": SO,
        "outcome": "ok",
        "error_type": None,
        "decision": None,
        "policy_id": "claims_refunds",
        "policy_version": "1+abc",
        "rule_ids": [],
        "approvers": [],
    }
    base.update(over)
    return store_mod().AuditEntry(**base)


async def test_a_second_completion_neither_changes_the_row_nor_audits_again() -> None:
    store = store_mod().InMemoryMcpStore()
    await store.begin_write(key="K", tool="t", payload_hash="h", jti=None, apr_id=None)
    await store.complete_write("K", {"n": 1}, audit=audit_entry("K"))
    await store.complete_write("K", {"n": 2}, audit=audit_entry("K"))
    assert len([e for e in store.audit if e.idempotency_key == "K"]) == 1
    row = await store.get_idempotency("K")
    assert row.status == "completed" and row.result == {"n": 1}


async def test_two_concurrent_recoveries_audit_once(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute=MONEY)
    claim = await env.claim_for(SO, eur("96.00"))
    args = await env.credit_args("K-rec", eur("96.00"), claim_id=claim)
    original = await env.ok("issue_credit_note", args)
    env.restart_with_new_store()  # the mcp database was lost; the ERP ledger still has the write
    first, second = await asyncio.gather(
        env.ok("issue_credit_note", args), env.ok("issue_credit_note", args)
    )
    assert first == second == original
    assert len([e for e in env.audit() if e.idempotency_key == "K-rec"]) == 1


async def test_an_audit_failure_still_leaves_the_row_pending_after_the_guard() -> None:
    store = store_mod().InMemoryMcpStore()
    await store.begin_write(key="K2", tool="t", payload_hash="h", jti=None, apr_id=None)
    store.fail_audit_next(RuntimeError("audit down"))
    with pytest.raises(RuntimeError):
        await store.complete_write("K2", {"n": 1}, audit=audit_entry("K2"))
    assert (await store.get_idempotency("K2")).status == "pending"
    await store.complete_write("K2", {"n": 1}, audit=audit_entry("K2"))
    assert len(store.audit) == 1
