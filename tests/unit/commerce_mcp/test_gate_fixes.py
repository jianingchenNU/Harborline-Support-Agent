# ruff: noqa: PT018
"""M2 gate fixes in commerce-mcp (design m23: "M2 gate fixes" G1 G2 G4 G5 G10 G11 G14 and "Owner
decisions" G3 G7 G9, send_document).

API assumptions (the implementer must provide these):

* `Deps.auto_execute: frozenset[str]` (default empty); `WriteEnv(auto_execute=...)` passes it.
  `build_server` raises (like `check_tool_names`: RuntimeError or ValueError) for a name that is
  not a write tool.
* `InMemoryMcpStore.fail_audit_next(exc)`: the next audit insert (a direct `append_audit` OR the
  audit part of `complete_write`) raises `exc` once; `complete_write` then leaves the row pending.
* `McpStore.complete_write(key, result, audit=entry)` writes completion and audit in one
  transaction (the keyword is optional, default None = completion only).
* The ERP gateway's `create_credit_note` / `create_refund` get `claim_id=`, `cancel_order` gets
  `fee=` (a Money, zero when no fee); the tools pass the policy's computed fee.
"""

from __future__ import annotations

import asyncio
import importlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from fakes.mcp_write_env import (
    BUYER,
    MUG_SKU,
    SO,
    SO_2,
    SO_PENDING,
    SO_PROD,
    TABLE_SKU,
    WriteEnv,
    eur,
    maybe_await,
    money_json,
)

MONEY_TOOLS = {"issue_credit_note", "issue_refund"}
_SINCE = datetime(2000, 1, 1, tzinfo=UTC)


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path)


@pytest.fixture
def auto_env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path, auto_execute=MONEY_TOOLS | {"cancel_order"})


async def _credit(env: WriteEnv, key: str, amount: str, claim_id: str, **kw: Any) -> dict[str, Any]:
    return await env.err(
        "issue_credit_note", await env.credit_args(key, eur(amount), claim_id=claim_id, **kw)
    )


# =============================== G1: the claim's payout is capped ===============================
async def test_repeated_credits_on_one_claim_pay_it_out_once(auto_env: WriteEnv) -> None:
    env = auto_env
    claim = await env.claim_for(SO, eur("96.00"))
    outcomes = []
    for i in range(4):
        result = await env.call(
            "issue_credit_note", await env.credit_args(f"K-rep-{i}", eur("96.00"), claim_id=claim)
        )
        outcomes.append("ok" if not result.is_error else result.structured_content["error"]["type"])
    assert outcomes == ["ok", "PolicyRejected", "PolicyRejected", "PolicyRejected"]
    assert len(await env.credit_notes()) == 1
    assert env.erp.calls.count("create_credit_note") == 1  # refused before the ERP call


async def test_a_claim_is_drawn_down_by_partial_credits_and_refunds(auto_env: WriteEnv) -> None:
    env = auto_env
    claim = await env.claim_for(SO, eur("96.00"))  # 12 mugs x EUR 8.00 = EUR 96.00
    await env.ok("issue_credit_note", await env.credit_args("K-1", eur("50.00"), claim_id=claim))
    error = await env.err(
        "issue_refund", await env.refund_args("K-2", eur("46.01"), claim_id=claim)
    )
    assert error["type"] == "PolicyRejected"  # only EUR 46.00 of the claim is left
    await env.ok("issue_refund", await env.refund_args("K-3", eur("46.00"), claim_id=claim))
    assert (await _credit(env, "K-4", "0.01", claim))["type"] == "PolicyRejected"
    assert len(await env.credit_notes()) == 1 and len(await env.refunds()) == 2


async def test_the_remaining_claim_value_is_the_eligible_amount(env: WriteEnv) -> None:
    claim = await env.claim_for(SO, eur("1150.00"))
    first = env.token("issue_credit_note", "K-a", amount=eur("1000.00"), claim_id=claim)
    await env.ok(
        "issue_credit_note",
        await env.credit_args("K-a", eur("1000.00"), token=first, claim_id=claim),
    )
    over = env.token("issue_credit_note", "K-b", amount=eur("150.01"), claim_id=claim)
    error = await env.err(
        "issue_credit_note",
        await env.credit_args("K-b", eur("150.01"), token=over, claim_id=claim),
    )
    assert error["type"] == "PolicyRejected"
    assert await env.idem("K-b") is None  # refused before the token was spent
    exact = env.token("issue_credit_note", "K-c", amount=eur("150.00"), claim_id=claim)
    out = await env.ok(
        "issue_credit_note",
        await env.credit_args("K-c", eur("150.00"), token=exact, claim_id=claim),
    )
    assert out["amount"] == money_json(eur("150.00"))


async def test_the_server_passes_the_claim_id_to_the_erp(env: WriteEnv) -> None:
    claim = await env.claim_for(SO, eur("1150.00"))
    seen: list[Any] = []
    original = env.erp.create_credit_note

    async def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("claim_id"))
        return await original(*args, **kwargs)

    env.erp.create_credit_note = spy
    token = env.token("issue_credit_note", "K-pass", amount=eur("1150.00"), claim_id=claim)
    await env.ok(
        "issue_credit_note",
        await env.credit_args("K-pass", eur("1150.00"), token=token, claim_id=claim),
    )
    assert seen == [claim]


# ============================== G2: claim quantities are capped ================================
async def test_a_claim_of_a_million_mugs_is_a_validation_error(env: WriteEnv) -> None:
    await env.deliver(SO)
    error = await env.err(
        "create_claim",
        {
            "so_no": SO,
            "type": "shortage",
            "lines": [{"sku": MUG_SKU, "qty_affected": 1_000_000}],
            "description": "x",
            "evidence_uris": [],
            "idempotency_key": "K-big",
        },
    )
    assert error["type"] == "ValidationError"
    assert (await env.ok("get_claims", {"so_no": SO}))["claims"] == []
    assert "create_claim" not in env.erp.calls  # refused before the ERP write


async def test_claim_quantities_are_cumulative(env: WriteEnv) -> None:
    await env.open_claim("K-c1", qty=60)  # 100 mugs on the order
    error = None
    try:
        await env.open_claim("K-c2", qty=41)
    except AssertionError:
        error = await env.err(
            "create_claim",
            {
                "so_no": SO,
                "type": "shortage",
                "lines": [{"sku": MUG_SKU, "qty_affected": 41}],
                "description": "x",
                "evidence_uris": [],
                "idempotency_key": "K-c2b",
            },
        )
    assert error is not None and error["type"] == "ValidationError"
    await env.open_claim("K-c3", qty=40)  # exactly the rest


# ======== G3 / M3.8: evidence_uris are never counted; with no photos on the ticket it is 0 ========
async def test_a_damage_claim_with_photos_is_still_needs_info(auto_env: WriteEnv) -> None:
    env = auto_env
    claim = await env.open_claim("K-dmg", qty=12, claim_type="damage")  # has evidence_uris
    error = await env.err(
        "issue_credit_note", await env.credit_args("K-dmg-cn", eur("96.00"), claim_id=claim)
    )
    assert error["type"] == "PolicyRejected"
    assert error["details"]["decision"] == "needs_info"
    assert "CLM-EVIDENCE-PHOTOS" in error["details"]["rule_ids"]
    assert await env.credit_notes() == []


async def test_a_damage_claim_with_photos_is_needs_info_even_with_a_token(env: WriteEnv) -> None:
    claim = await env.open_claim("K-dmg", qty=23, sku=TABLE_SKU, claim_type="damage")
    token = env.token("issue_credit_note", "K-t", amount=eur("1150.00"), claim_id=claim)
    error = await env.err(
        "issue_credit_note",
        await env.credit_args("K-t", eur("1150.00"), token=token, claim_id=claim),
    )
    assert error["type"] == "PolicyRejected"
    assert "CLM-EVIDENCE-PHOTOS" in error["details"]["rule_ids"]
    assert await env.idem("K-t") is None


@pytest.mark.parametrize("claim_type", ["shortage", "wrong_item", "quality"])
async def test_other_claim_types_need_no_photos_and_reach_the_auto_band(
    auto_env: WriteEnv, claim_type: str
) -> None:
    env = auto_env
    claim = await env.open_claim("K-x", qty=12, claim_type=claim_type, evidence=[])
    out = await env.ok(
        "issue_credit_note", await env.credit_args("K-x-cn", eur("96.00"), claim_id=claim)
    )
    assert out["amount"] == money_json(eur("96.00"))
    entry = env.audit()[-1]
    assert entry.decision == "auto_approve" and entry.jti is None


# =========================== G4: per-buyer serialisation of auto money ==========================
async def _auto_args(env: WriteEnv, so: str, key: str) -> dict[str, Any]:
    claim = await env.claim_for(so, eur("180.00"))  # USD 194.40 each; 30-day cap USD 600
    return await env.credit_args(key, eur("180.00"), so_no=so, claim_id=claim)


async def test_concurrent_auto_credits_of_one_buyer_cannot_beat_the_30_day_cap(
    auto_env: WriteEnv,
) -> None:
    env = auto_env
    for i in range(2):  # 2 x USD 194.40 = 388.80 used
        await env.ok("issue_credit_note", await _auto_args(env, SO, f"P{i}"))
    a, b = await _auto_args(env, SO, "C1"), await _auto_args(env, SO_2, "C2")
    first, second = await asyncio.gather(
        env.call("issue_credit_note", a), env.call("issue_credit_note", b)
    )
    results = [first, second]
    assert sum(not r.is_error for r in results) == 1  # 388.80 + 194.40 fits, + 194.40 does not
    (failed,) = [r for r in results if r.is_error]
    error = failed.structured_content["error"]
    assert error["type"] == "Unauthorized"  # it needs an approval instead
    autos = [e for e in env.audit() if e.outcome == "ok" and e.decision == "auto_approve"]
    assert len(autos) == 3
    total = sum(e.amount_minor or 0 for e in autos)
    assert total * 108 <= 600 * 100 * 100  # EUR minor x 1.08 <= USD 600


# ============================ G5: completion and audit are atomic ==============================
async def test_an_audit_failure_after_the_erp_write_leaves_the_row_pending_then_recovers(
    auto_env: WriteEnv,
) -> None:
    env = auto_env
    claim = await env.claim_for(SO, eur("96.00"))
    args = await env.credit_args("K-aud", eur("96.00"), claim_id=claim)
    env.store.fail_audit_next(RuntimeError("audit store down"))
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Unavailable"
    assert len(await env.credit_notes()) == 1  # the ERP did book it
    row = await env.idem("K-aud")
    assert row is not None and row.status == "pending"  # not completed without its audit row
    assert env.audit() == []

    out = await env.ok("issue_credit_note", args)  # the retry recovers from the ERP ledger
    assert out["amount"] == money_json(eur("96.00"))
    assert len(await env.credit_notes()) == 1
    row = await env.idem("K-aud")
    assert row is not None and row.status == "completed"
    audited = [e for e in env.audit() if e.idempotency_key == "K-aud"]
    assert len(audited) == 1 and audited[0].decision == "auto_approve" and audited[0].recovered
    got = await maybe_await(env.store.auto_approved_total(BUYER, _SINCE))
    assert [(m.amount_minor, m.currency) for m in got] == [(9600, "EUR")]  # counted once


async def test_a_failing_error_audit_never_replaces_the_original_error(env: WriteEnv) -> None:
    claim = await env.claim_for(SO, eur("1150.00"))
    args = await env.credit_args("K-orig", eur("1150.00"), claim_id=claim)  # no token
    env.store.fail_audit_next(RuntimeError("audit store down"))
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Unauthorized"  # the caller sees the original error
    assert "audit" not in error["message"].lower()


async def test_a_failing_error_audit_keeps_a_policy_rejection(env: WriteEnv) -> None:
    claim = await env.open_claim("K-claim", qty=12, claim_type="damage")
    env.store.fail_audit_next(RuntimeError("audit store down"))
    error = await env.err(
        "issue_credit_note", await env.credit_args("K-pr", eur("96.00"), claim_id=claim)
    )
    assert error["type"] == "PolicyRejected"


async def test_a_completed_row_without_an_audit_row_is_audited_on_replay(
    auto_env: WriteEnv,
) -> None:
    env = auto_env
    claim = await env.claim_for(SO, eur("96.00"))
    args = await env.credit_args("K-legacy", eur("96.00"), claim_id=claim)
    original = await env.ok("issue_credit_note", args)
    env.store.audit.clear()  # a legacy row: completed before audit and completion were atomic
    assert await env.ok("issue_credit_note", args) == original
    entries = [e for e in env.audit() if e.idempotency_key == "K-legacy"]
    assert (
        len(entries) == 1 and entries[0].outcome == "ok" and entries[0].decision == "auto_approve"
    )
    assert await env.ok("issue_credit_note", args) == original
    assert len([e for e in env.audit() if e.idempotency_key == "K-legacy"]) == 1  # once


async def test_a_normal_replay_writes_no_second_audit_row(auto_env: WriteEnv) -> None:
    env = auto_env
    claim = await env.claim_for(SO, eur("96.00"))
    args = await env.credit_args("K-same", eur("96.00"), claim_id=claim)
    await env.ok("issue_credit_note", args)
    await env.ok("issue_credit_note", args)
    assert len([e for e in env.audit() if e.idempotency_key == "K-same"]) == 1


# ============================ G7: the cancellation fee is booked ===============================
async def _spy_cancel(env: WriteEnv) -> list[Any]:
    seen: list[Any] = []
    original = env.erp.cancel_order

    async def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("fee"))
        return await original(*args, **kwargs)

    env.erp.cancel_order = spy
    return seen


async def test_cancel_in_production_books_the_policy_fee_as_one_invoice(env: WriteEnv) -> None:
    seen = await _spy_cancel(env)
    version = await env.version(SO_PROD)
    key = "K-cxl-fee"
    args = {"so_no": SO_PROD, "expected_version": version, "reason_code": "buyer_request",
            "idempotency_key": key}  # fmt: skip
    token = env.token(
        "cancel_order",
        key,
        so_no=SO_PROD,
        args={"so_no": SO_PROD, "reason_code": "buyer_request"},
    )
    out = await env.ok("cancel_order", {**args, "approval_token": token})
    assert out["fee"] == money_json(eur("150.00"))
    assert seen == [eur("150.00")]  # the policy's fee goes to the ERP
    invoices = await env.erp.get_invoices(BUYER, SO_PROD)
    fees = [i for i in invoices if i.kind == "invoice"]
    assert [(i.amount) for i in fees] == [eur("150.00")]
    assert not [i for i in invoices if i.kind == "credit_note"]
    record = await env.erp.lookup_idempotency(key)
    assert record is not None and record.result["fee_invoice_number"] == fees[0].number


async def test_a_free_cancellation_books_no_invoice(auto_env: WriteEnv) -> None:
    env = auto_env
    seen = await _spy_cancel(env)
    version = await env.version(SO_PENDING)
    out = await env.ok(
        "cancel_order",
        {
            "so_no": SO_PENDING,
            "expected_version": version,
            "reason_code": "buyer_request",
            "idempotency_key": "K-free",
        },
    )
    assert out["fee"] == money_json(eur(0))
    assert seen == [eur(0)]
    assert [i for i in await env.erp.get_invoices(BUYER, SO_PENDING) if i.kind == "invoice"] == []
    record = await env.erp.lookup_idempotency("K-free")
    assert record is not None and record.result["fee_invoice_id"] is None


# ========================== G9: the auto-execution allowlist ===================================
async def _auto_credit(env: WriteEnv, key: str, **kw: Any) -> dict[str, Any]:
    claim = await env.claim_for(SO, eur("96.00"))
    return await env.credit_args(key, eur("96.00"), claim_id=claim, **kw)


async def test_by_default_an_auto_approve_verdict_still_needs_a_token(env: WriteEnv) -> None:
    args = await _auto_credit(env, "K-def")
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "Unauthorized"
    assert error["details"]["required_approvers"] == []  # the verdict has no approvers
    assert await env.credit_notes() == []
    assert "create_credit_note" not in env.erp.calls


async def test_a_token_executes_an_auto_approve_verdict_when_not_allowlisted(
    env: WriteEnv,
) -> None:
    claim = await env.claim_for(SO, eur("96.00"))
    token = env.token(
        "issue_credit_note", "K-tok", amount=eur("96.00"), claim_id=claim, jti="jti-auto"
    )
    out = await env.ok(
        "issue_credit_note",
        await env.credit_args("K-tok", eur("96.00"), token=token, claim_id=claim),
    )
    assert out["amount"] == money_json(eur("96.00"))
    assert await maybe_await(env.store.is_jti_used("jti-auto"))  # consumed
    entry = env.audit()[-1]
    assert entry.decision == "auto_approve" and entry.jti == "jti-auto"
    assert len(await env.credit_notes()) == 1


async def test_an_allowlisted_tool_runs_an_auto_approve_verdict_without_a_token(
    auto_env: WriteEnv,
) -> None:
    env = auto_env
    out = await env.ok("issue_credit_note", await _auto_credit(env, "K-allow"))
    assert out["amount"] == money_json(eur("96.00"))
    entry = env.audit()[-1]
    assert (entry.decision, entry.jti, entry.approvers) == ("auto_approve", None, ())


async def test_the_allowlist_is_per_tool(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, auto_execute={"issue_refund"})
    error = await env.err("issue_credit_note", await _auto_credit(env, "K-cn"))
    assert error["type"] == "Unauthorized"
    claim = await env.claim_for(SO, eur("96.00"))
    out = await env.ok("issue_refund", await env.refund_args("K-rf", eur("96.00"), claim_id=claim))
    assert out["amount"] == money_json(eur("96.00"))


async def test_the_allowlist_never_covers_a_needs_approval_verdict(auto_env: WriteEnv) -> None:
    env = auto_env
    claim = await env.claim_for(SO, eur("1150.00"))
    error = await env.err(
        "issue_credit_note",
        await env.credit_args("K-big", eur("1150.00"), claim_id=claim),
    )
    assert error["type"] == "Unauthorized"
    assert error["details"]["required_approvers"] == ["supervisor"]


async def test_the_cap_still_applies_to_an_allowlisted_tool(auto_env: WriteEnv) -> None:
    env = auto_env
    for i in range(3):  # USD 583.20 of the USD 600 cap
        await env.ok("issue_credit_note", await _auto_args(env, SO, f"P{i}"))
    error = await env.err("issue_credit_note", await _auto_args(env, SO, "P3"))
    assert error["type"] == "Unauthorized"  # outside the band now: an approval is needed


@pytest.mark.parametrize(
    "meta",
    [
        {"autonomy": "L3"},
        {"autonomy": {"issue_credit_note": "L3"}},
        {"auto_execute": ["issue_credit_note"]},
        {"auto_execute_actions": "issue_credit_note"},
    ],
)
async def test_autonomy_in_meta_is_ignored(env: WriteEnv, meta: dict[str, Any]) -> None:
    error = await env.err("issue_credit_note", await _auto_credit(env, "K-meta"), extra_meta=meta)
    assert error["type"] == "Unauthorized"
    assert await env.credit_notes() == []


async def test_autonomy_in_the_arguments_is_rejected_by_the_schema(env: WriteEnv) -> None:
    args = {**await _auto_credit(env, "K-arg"), "autonomy": "L3"}
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "ValidationError"
    assert await env.credit_notes() == []


async def test_a_token_sent_for_an_allowlisted_auto_action_is_verified_and_consumed(
    auto_env: WriteEnv,
) -> None:
    env = auto_env
    claim = await env.claim_for(SO, eur("96.00"))
    token = env.token(
        "issue_credit_note", "K-use", amount=eur("96.00"), claim_id=claim, jti="jti-used"
    )
    await env.ok(
        "issue_credit_note",
        await env.credit_args("K-use", eur("96.00"), token=token, claim_id=claim),
    )
    assert await maybe_await(env.store.is_jti_used("jti-used"))
    assert env.audit()[-1].jti == "jti-used"


async def test_a_bad_token_for_an_allowlisted_auto_action_is_not_ignored(
    auto_env: WriteEnv,
) -> None:
    env = auto_env
    claim = await env.claim_for(SO, eur("96.00"))
    wrong = env.token("issue_credit_note", "K-bad", amount=eur("95.00"), claim_id=claim)
    error = await env.err(
        "issue_credit_note",
        await env.credit_args("K-bad", eur("96.00"), token=wrong, claim_id=claim),
    )
    assert error["type"] == "Unauthorized" and "scope mismatch" in error["message"]
    forged = await env.err(
        "issue_credit_note",
        await env.credit_args("K-forged", eur("96.00"), token="not.a.token", claim_id=claim),
    )
    assert forged["type"] == "Unauthorized"
    assert await env.credit_notes() == []


@pytest.mark.parametrize("name", ["issue_credit_notes", "get_order", "raw_sql", ""])
def test_startup_fails_on_an_unknown_allowlist_name(tmp_path: Path, name: str) -> None:
    env = WriteEnv(tmp_path)
    server_mod = importlib.import_module("commerce_mcp.server")
    with pytest.raises((RuntimeError, ValueError)):
        server_mod.build_server(
            server_mod.Deps(
                erp=env.erp,
                logistics=env.logistics,
                store=env.store,
                keys=env.signer.keyset(),
                clock=env.clock,
                auto_execute=frozenset({"issue_credit_note", name}),
            )
        )


# ======================== G10: an approvable ship_to change is refused =========================
async def _ship_to_args(env: WriteEnv, country: str, key: str) -> dict[str, Any]:
    return {
        "so_no": SO_PROD,
        "expected_version": await env.version(SO_PROD),
        "ship_to": {"line1": "1 Harbour Rd", "city": "Port", "country": country},
        "idempotency_key": key,
    }


async def test_an_approvable_ship_to_change_is_a_validation_error_without_a_token(
    env: WriteEnv,
) -> None:
    error = await env.err("request_order_change", await _ship_to_args(env, "Norway", "K-st"))
    assert error["type"] == "ValidationError"
    assert "change_order_lines" not in env.erp.calls


async def test_an_approvable_ship_to_change_is_a_validation_error_with_a_token(
    env: WriteEnv,
) -> None:
    args = await _ship_to_args(env, "Norway", "K-st2")
    token = env.token(
        "request_order_change",
        "K-st2",
        so_no=SO_PROD,
        args={"so_no": SO_PROD, "changes": None, "ship_to": args["ship_to"]},
        jti="jti-st",
    )
    error = await env.err("request_order_change", {**args, "approval_token": token})
    assert error["type"] == "ValidationError"
    assert not await maybe_await(env.store.is_jti_used("jti-st"))  # not burned
    assert await env.idem("K-st2") is None


async def test_a_sanctioned_ship_to_still_escalates(env: WriteEnv) -> None:
    error = await env.err(
        "request_order_change", await _ship_to_args(env, "Restrictedland", "K-st3")
    )
    assert error["type"] == "PolicyRejected" and error["details"]["decision"] == "escalate"


# ========================== G11: two-key approvals need distinct approvers =====================
@pytest.mark.parametrize("approver_ids", [("sam",), ("sam", "sam")])
async def test_two_roles_from_one_approver_are_not_two_keys(
    env: WriteEnv, approver_ids: tuple[str, ...]
) -> None:
    claim = await env.claim_for(SO, eur("2400.00"))  # USD 2,592: finance AND supervisor
    token = env.token(
        "issue_refund",
        "K-2k",
        amount=eur("2400.00"),
        roles=["finance", "supervisor"],
        approver_ids=approver_ids,
        claim_id=claim,
        jti="jti-2k",
    )
    error = await env.err(
        "issue_refund",
        await env.refund_args("K-2k", eur("2400.00"), token=token, claim_id=claim),
    )
    assert error["type"] == "Unauthorized"
    assert "distinct approvers" in error["message"]
    assert await env.refunds() == []
    assert await env.idem("K-2k") is None  # not burned
    assert not await maybe_await(env.store.is_jti_used("jti-2k"))


async def test_a_single_key_verdict_needs_only_one_approver(env: WriteEnv) -> None:
    claim = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-1k", amount=eur("1150.00"), claim_id=claim)
    out = await env.ok(
        "issue_credit_note",
        await env.credit_args("K-1k", eur("1150.00"), token=token, claim_id=claim),
    )
    assert out["amount"] == money_json(eur("1150.00"))


# ============================ G14: the sender must be verified (_meta) =========================
@pytest.mark.parametrize("sender", [None, False], ids=["missing", "false"])
async def test_an_unverified_sender_escalates_money_writes(
    env: WriteEnv, sender: bool | None
) -> None:
    claim = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-uv", amount=eur("1150.00"), claim_id=claim)
    error = await env.err(
        "issue_credit_note",
        await env.credit_args("K-uv", eur("1150.00"), token=token, claim_id=claim),
        sender_verified=sender,
    )
    assert error["type"] == "PolicyRejected"
    assert error["details"]["decision"] == "escalate"
    assert "CLM-SENDER-VERIFIED" in error["details"]["rule_ids"]
    assert await env.credit_notes() == []
    assert await env.idem("K-uv") is None


@pytest.mark.parametrize("sender", [None, False], ids=["missing", "false"])
async def test_an_unverified_sender_escalates_cancel_and_order_change(
    env: WriteEnv, sender: bool | None
) -> None:
    version = await env.version(SO_PROD)
    cancel = {"so_no": SO_PROD, "expected_version": version, "reason_code": "x",
              "idempotency_key": "K-uc"}  # fmt: skip
    error = await env.err("cancel_order", cancel, sender_verified=sender)
    assert "CXL-SENDER-VERIFIED" in error["details"]["rule_ids"]
    change = {
        "so_no": SO_PROD,
        "expected_version": version,
        "changes": [{"sku": TABLE_SKU, "new_qty": 25}],
        "idempotency_key": "K-uo",
    }
    error = await env.err("request_order_change", change, sender_verified=sender)
    assert "CHG-SENDER-VERIFIED" in error["details"]["rule_ids"]
    assert "cancel_order" not in env.erp.calls and "change_order_lines" not in env.erp.calls


async def test_a_verified_sender_is_judged_on_the_facts(env: WriteEnv) -> None:
    claim = await env.claim_for(SO, eur("1150.00"))
    token = env.token("issue_credit_note", "K-v", amount=eur("1150.00"), claim_id=claim)
    out = await env.ok(
        "issue_credit_note",
        await env.credit_args("K-v", eur("1150.00"), token=token, claim_id=claim),
        sender_verified=True,
    )
    assert out["amount"] == money_json(eur("1150.00"))


async def test_a_sender_verified_argument_cannot_replace_the_meta(env: WriteEnv) -> None:
    args = {**await _auto_credit(env, "K-forge"), "sender_verified": True}
    error = await env.err("issue_credit_note", args, sender_verified=False)
    assert error["type"] in {"ValidationError", "PolicyRejected"}
    assert await env.credit_notes() == []


# ============================ send_document: not issued -> ValidationError =====================
async def test_a_document_type_the_order_has_not_issued_is_a_validation_error(
    env: WriteEnv,
) -> None:
    error = await env.err(
        "send_document",
        {"so_no": SO, "doc_type": "PL", "to_contact_id": "C-10421-1", "idempotency_key": "K-pl"},
    )
    assert error["type"] == "ValidationError"
    assert "no issued PL document" in error["message"]


async def test_a_contact_that_is_not_a_verified_contact_of_the_buyer_is_not_found(
    env: WriteEnv,
) -> None:
    error = await env.err(
        "send_document",
        {"so_no": SO, "doc_type": "CI", "to_contact_id": "C-20001-1", "idempotency_key": "K-fc"},
    )
    assert error["type"] == "NotFound"


# ============================ the fault hook itself is available ===============================
