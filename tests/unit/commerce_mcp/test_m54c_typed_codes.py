# ruff: noqa: PT018
"""M5.4c (m5b-plan §4.4, §12, review finding S4, S-R2-1) and the commerce-mcp half of T-API-5:
every error of the write path carries a typed `details.code`, so that `execute_actions`
classifies an outcome by code and never by message text.

Owner decisions binding these tests (quoted):
- mandate (2026-12-19): "exactly-once execution after resume ... no token in checkpoints or
  logs";
- plan §4.4: "Outcome, classified on commerce-mcp's typed `details.code` (S4: never on the
  message text ...) ... An unknown or missing `details.code` is `refused` (fail closed), never a
  new round";
- plan §12 (contracts/mcp-tools.md): the closed code set `token_required`, `token_invalid`,
  `token_expired`, `token_lifetime`, `token_already_used`, `scope_mismatch`,
  `approvers_not_covered`, `distinct_approvers`, `version_conflict`, `in_progress`, `busy`,
  `idempotency_key_reuse`; "existing detail fields kept ... no message text changes".

Note on names: the plan's code for a replayed token is `token_already_used` (the recorded
OUTCOME in §4.4 is `token_spent`); this file uses the plan's code.

In-process commerce-mcp over the FakeErpAdapter, in-memory store, TestSigner tokens. The `busy`
code needs the Postgres store: tests/integration/test_m54c_busy_pg.py.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from fakes.approval_tokens import TestSigner
from fakes.erp_builders import idem_key
from fakes.m54c_env import CRASH, McpWorld
from fakes.mcp_write_env import SO, WriteEnv, eur

pytestmark = pytest.mark.asyncio


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path, delivered_on=date(2026, 12, 5))


async def credit_call(
    env: WriteEnv, amount: str = "1150.00", *, token: bool = True, **token_kw: Any
) -> tuple[dict[str, Any], str | None]:
    claim = await env.claim_for(SO, eur(amount))
    key = idem_key("m54c")
    minted = (
        env.token("issue_credit_note", key, amount=eur(amount), claim_id=claim, **token_kw)
        if token
        else None
    )
    args = await env.credit_args(key, eur(amount), claim_id=claim, token=minted)
    return args, minted


def code_of(error: dict[str, Any]) -> Any:
    return error["details"].get("code")


async def refused(env: WriteEnv, args: dict[str, Any], token: str | None) -> dict[str, Any]:
    error = await env.err("issue_credit_note", args)
    assert token is None or token not in json.dumps(error)  # never echoed
    assert "create_credit_note" not in env.erp.calls  # nothing was written
    return error


async def test_no_token_is_token_required_and_keeps_the_required_approvers(env: WriteEnv) -> None:
    args, _ = await credit_call(env, token=False)
    error = await refused(env, args, None)
    assert error["type"] == "Unauthorized" and code_of(error) == "token_required"
    assert error["details"]["required_approvers"] == ["supervisor"]  # the existing detail stays
    assert "approval token required" in error["message"]  # no message text change


async def test_a_token_that_is_not_one_is_token_invalid(env: WriteEnv) -> None:
    args, _ = await credit_call(env, token=False)
    args["approval_token"] = "not.a.jwt"
    error = await refused(env, args, None)
    assert error["type"] == "Unauthorized" and code_of(error) == "token_invalid"


async def test_a_tampered_token_is_token_invalid(env: WriteEnv) -> None:
    args, token = await credit_call(env)
    assert token is not None
    args["approval_token"] = env.signer.tamper(token, amount_minor=1)
    error = await refused(env, args, token)
    assert error["type"] == "Unauthorized" and code_of(error) == "token_invalid"


async def test_a_token_past_its_expiry_is_token_expired(env: WriteEnv) -> None:
    claim = await env.claim_for(SO, eur("1150.00"))
    key = idem_key("m54c-expired")
    scope = env.scope("issue_credit_note", key, amount=eur("1150.00"), claim_id=claim)
    token = env.signer.mint(
        scope,
        roles=["supervisor"],
        approver_ids=("sam",),
        now=env.clock() - timedelta(hours=2),
        ttl=600,
    )
    args = await env.credit_args(key, eur("1150.00"), claim_id=claim, token=token)
    error = await refused(env, args, token)
    assert error["type"] == "Unauthorized" and code_of(error) == "token_expired"


async def test_a_token_lived_longer_than_15_minutes_is_token_lifetime(env: WriteEnv) -> None:
    claim = await env.claim_for(SO, eur("1150.00"))
    key = idem_key("m54c-lifetime")
    scope = env.scope("issue_credit_note", key, amount=eur("1150.00"), claim_id=claim)
    token = env.signer.mint(
        scope, roles=["supervisor"], approver_ids=("sam",), now=env.clock(), ttl=1000
    )
    args = await env.credit_args(key, eur("1150.00"), claim_id=claim, token=token)
    error = await refused(env, args, token)
    assert error["type"] == "Unauthorized" and code_of(error) == "token_lifetime"


async def test_a_replayed_token_is_token_already_used(env: WriteEnv) -> None:
    args, token = await credit_call(env)
    assert token is not None
    await env.ok("issue_credit_note", args)  # the first use
    replay = await env.credit_args(
        idem_key("m54c-replay"), eur("1150.00"), claim_id=args["claim_id"], token=token
    )
    error = await env.err("issue_credit_note", replay)
    assert error["type"] == "Unauthorized" and code_of(error) == "token_already_used"
    assert "token already used" in error["message"]  # the 06 scenario still reads this text
    assert len(await env.credit_notes()) == 1


async def test_a_token_for_another_amount_is_scope_mismatch(env: WriteEnv) -> None:
    claim = await env.claim_for(SO, eur("1150.00"))
    key = idem_key("m54c-scope")
    token = env.token("issue_credit_note", key, amount=eur("900.00"), claim_id=claim)
    args = await env.credit_args(key, eur("1150.00"), claim_id=claim, token=token)
    error = await refused(env, args, token)
    assert error["type"] == "Unauthorized" and code_of(error) == "scope_mismatch"
    assert not await env.store.is_jti_used(json.loads(_payload(token))["jti"])


async def test_understated_approvers_are_refused_as_approvers_not_covered(env: WriteEnv) -> None:
    """T-API-5, commerce-mcp half: a token whose roles are only `supervisor` for a EUR 2,400
    refund (USD 2,592, rule REF-TWO-KEY: finance and supervisor) is refused, nothing is
    written and the token stays unspent."""
    claim = await env.claim_for(SO, eur("2400.00"))
    key = idem_key("m54c-understated")
    token = env.token(
        "issue_refund", key, amount=eur("2400.00"), claim_id=claim, roles=("supervisor",)
    )
    args = await env.refund_args(key, eur("2400.00"), claim_id=claim, token=token)
    error = await env.err("issue_refund", args)
    assert error["type"] == "Unauthorized" and code_of(error) == "approvers_not_covered"
    assert error["details"]["required_approvers"] == ["finance", "supervisor"]
    assert await env.refunds() == []
    assert "create_refund" not in env.erp.calls
    assert not await env.store.is_jti_used(json.loads(_payload(token))["jti"])


async def test_two_keys_by_one_person_are_distinct_approvers(env: WriteEnv) -> None:
    claim = await env.claim_for(SO, eur("2400.00"))
    key = idem_key("m54c-distinct")
    token = env.token(
        "issue_refund",
        key,
        amount=eur("2400.00"),
        claim_id=claim,
        roles=("finance", "supervisor"),
        approver_ids=("sam",),
    )
    args = await env.refund_args(key, eur("2400.00"), claim_id=claim, token=token)
    error = await env.err("issue_refund", args)
    assert error["type"] == "Unauthorized" and code_of(error) == "distinct_approvers"
    assert await env.refunds() == []


async def test_a_stale_expected_version_is_version_conflict_with_the_current_version(
    env: WriteEnv,
) -> None:
    args, _ = await credit_call(env)
    version = await env.version()
    args["expected_version"] = str(int(version) - 1)
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Conflict" and code_of(error) == "version_conflict"
    assert error["details"]["current_version"] == version  # the existing detail stays
    assert await env.credit_notes() == []


async def test_a_key_reused_with_another_payload_is_idempotency_key_reuse(env: WriteEnv) -> None:
    args, _ = await credit_call(env)
    await env.ok("issue_credit_note", args)
    other = {**args, "amount": {"amount_minor": 100, "currency": "EUR"}}
    error = await env.err("issue_credit_note", other)
    assert error["type"] == "ValidationError" and code_of(error) == "idempotency_key_reuse"
    assert error["details"]["idempotency_key"] == args["idempotency_key"]


async def test_a_pending_write_inside_the_window_is_in_progress_and_retryable(
    tmp_path: Path,
) -> None:
    """The server died after `begin_write` (fault hook of the plan's S15 harness): the same key
    within 30 s is a retryable Conflict with code `in_progress` (retried in the node)."""
    world = McpWorld(tmp_path, signer=TestSigner(), delivered_on=date(2026, 12, 5))
    env = world.wenv
    claim = await env.claim_for(SO, eur("1150.00"))
    key = idem_key("m54c-pending")
    token = env.token("issue_credit_note", key, amount=eur("1150.00"), claim_id=claim)
    args = await env.credit_args(key, eur("1150.00"), claim_id=claim, token=token)
    world.fail_after_begin_write = True
    meta = {"ticket_id": "HL-#100231", "sender_verified": True, "acting_buyer_id": env.buyer}
    with pytest.raises(CRASH):
        await world("issue_credit_note", args, meta=meta)
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Conflict" and code_of(error) == "in_progress"
    assert error["retryable"] is True
    assert error["details"]["idempotency_key"] == key
    assert await env.credit_notes() == []
    # past the 30 s window the earlier attempt is treated as never landed; its jti stays burned
    world.clock.advance(31)
    again = await env.err("issue_credit_note", args)
    assert again["type"] == "Unauthorized" and code_of(again) == "token_already_used"


async def test_a_landed_write_after_the_crash_is_answered_from_the_ledger(tmp_path: Path) -> None:
    """C3: the ERP committed and the server died before `complete_write`: the same call returns
    the result (step 2 precedes the token step)."""
    world = McpWorld(tmp_path, signer=TestSigner(), delivered_on=date(2026, 12, 5))
    env = world.wenv
    claim = await env.claim_for(SO, eur("1150.00"))
    key = idem_key("m54c-landed")
    token = env.token("issue_credit_note", key, amount=eur("1150.00"), claim_id=claim)
    args = await env.credit_args(key, eur("1150.00"), claim_id=claim, token=token)
    world.fail_after_erp_commit("create_credit_note")
    meta = {"ticket_id": "HL-#100231", "sender_verified": True, "acting_buyer_id": env.buyer}
    with pytest.raises(CRASH):
        await world("issue_credit_note", args, meta=meta)
    out = await env.ok("issue_credit_note", args)
    assert out["amount"]["amount_minor"] == 115_000
    assert len(await env.credit_notes()) == 1


def _payload(token: str) -> str:
    import base64

    part = token.split(".")[1]
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)).decode()
