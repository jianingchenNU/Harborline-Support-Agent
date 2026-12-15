# ruff: noqa: PT018
"""commerce-mcp write tools: policy facts come from the ERP only, the per-entity lock, and the
append-only write_audit.

Facts rule (design m23): the server re-derives every fact from gateway/store reads (order,
buyer, claim lines x ERP unit prices, evidence from the store, delivery from logistics). The
request supplies only the amount; it can never supply `paid_amount`, `buyer_flags`,
`evidence_photos_count` and so on."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
from typing import Any

import pytest

from fakes.mcp_write_env import (
    SO,
    SO_2,
    TABLE_SKU,
    WriteEnv,
    eur,
    money_json,
)


@pytest.fixture
def env(tmp_path: Path) -> WriteEnv:
    return WriteEnv(tmp_path)


def _policy_version(policy_id: str) -> str:
    registry = importlib.import_module("policy").default_registry()
    return str(registry.get(policy_id).policy_version)


# --- facts from the ERP only ----
async def test_amount_above_the_erp_claim_value_is_rejected_even_with_a_matching_token(
    env: WriteEnv,
) -> None:
    claim_id = await env.open_claim("K-claim", qty=12)  # ERP claim lines: 12 x EUR 8.00 = EUR 96.00
    token = env.token("issue_credit_note", "K-over", amount=eur("1150.00"))
    args = await env.credit_args("K-over", eur("1150.00"), token=token, claim_id=claim_id)
    error = await env.err("issue_credit_note", args)
    assert error["type"] == "PolicyRejected"
    assert await env.credit_notes() == []
    assert await env.erp.lookup_idempotency("K-over") is None


async def test_claim_value_comes_from_erp_prices_not_from_the_claim_amount(env: WriteEnv) -> None:
    # 23 tables x EUR 50.00 = EUR 1,150.00 from the order lines; the claim itself stores amount 0
    claim_id = await env.open_claim("K-claim", sku=TABLE_SKU, qty=23)
    token = env.token("issue_credit_note", "K-ok", amount=eur("1150.00"))
    args = await env.credit_args("K-ok", eur("1150.00"), token=token, claim_id=claim_id)
    out = await env.ok("issue_credit_note", args)
    assert out["amount"] == money_json(eur("1150.00"))


async def test_a_claim_of_another_order_cannot_be_used(env: WriteEnv) -> None:
    claim_id = await env.open_claim("K-claim", qty=12)
    args = await env.credit_args("K-wrong", eur("96.00"), so_no=SO_2, claim_id=claim_id)
    error = await env.err("issue_credit_note", args)
    assert error["type"] in {"NotFound", "PolicyRejected", "ValidationError"}
    assert await env.credit_notes(SO_2) == []


@pytest.mark.parametrize(
    "extra",
    [
        {"evidence_photos_count": 5},
        {"buyer_flags": []},
        {"paid_amount": {"amount_minor": 99_999_999, "currency": "EUR"}},
        {"sender_verified": True, "fx_to_usd": "9.99"},
    ],
    ids=["evidence", "flags", "paid", "sender_fx"],
)
async def test_extra_fact_fields_in_the_request_never_change_the_verdict(
    env: WriteEnv, extra: dict[str, Any]
) -> None:
    # A damage claim WITHOUT stored evidence: the ERP/store facts say needs_info (no photos).
    claim_id = await env.open_claim("K-claim", qty=12, evidence=[])
    base = await env.credit_args("K-nophotos", eur("96.00"), claim_id=claim_id)
    baseline = await env.err("issue_credit_note", base)
    assert baseline["type"] == "PolicyRejected"
    assert "CLM-EVIDENCE-PHOTOS" in baseline["details"]["rule_ids"]

    forged = {**await env.credit_args("K-nophotos-2", eur("96.00"), claim_id=claim_id), **extra}
    error = await env.err("issue_credit_note", forged)
    # either rejected as unknown fields, or ignored and judged on ERP facts: same outcome
    assert error["type"] in {"ValidationError", "PolicyRejected"}
    if error["type"] == "PolicyRejected":
        assert error["details"]["rule_ids"] == baseline["details"]["rule_ids"]
    assert await env.credit_notes() == []


async def test_forged_paid_amount_cannot_get_past_the_cumulative_cap(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, existing_credit_minor=1_750_000)  # EUR 17,500 already credited
    token = env.token("issue_credit_note", "K-cap", amount=eur("1150.00"))
    args = await env.credit_args("K-cap", eur("1150.00"), token=token)
    forged = {**args, "paid_amount": {"amount_minor": 99_999_999, "currency": "EUR"}}
    for call in (args, forged):
        error = await env.err("issue_credit_note", call)
        assert error["type"] in {"ValidationError", "PolicyRejected"}
    assert len(await env.credit_notes()) == 1  # only the seeded EUR 17,500 note


async def test_cumulative_cap_rejects_with_the_rule_id(tmp_path: Path) -> None:
    env = WriteEnv(tmp_path, existing_credit_minor=1_750_000)  # paid 18,400; credits 17,500
    token = env.token("issue_credit_note", "K-cap", amount=eur("1150.00"), roles=["supervisor"])
    error = await env.err(
        "issue_credit_note", await env.credit_args("K-cap", eur("1150.00"), token=token)
    )
    assert error["type"] == "PolicyRejected"
    assert "REF-CUMULATIVE-CAP" in error["details"]["rule_ids"]
    assert error["details"]["decision"] == "reject"
    assert error["details"]["policy_version"] == _policy_version("claims_refunds")
    assert "create_credit_note" not in env.erp.calls
    assert await env.idem("K-cap") is None  # refused before begin_write: token not burned


async def test_damage_claim_outside_the_window_is_rejected(tmp_path: Path) -> None:
    from datetime import timedelta

    env = WriteEnv(tmp_path)
    late = WriteEnv(tmp_path / "late", delivered_on=env.clock().date() - timedelta(days=10))
    claim_id = await late.open_claim("K-claim", qty=12)
    error = await late.err(
        "issue_credit_note", await late.credit_args("K-late", eur("96.00"), claim_id=claim_id)
    )
    assert error["type"] == "PolicyRejected"
    assert "CLM-WINDOW-DAMAGE-7D" in error["details"]["rule_ids"]


# --- the lock key is (entity_type, entity_id) ----
async def test_concurrent_credit_notes_on_one_order_serialize(env: WriteEnv) -> None:
    version = await env.version()
    calls = []
    for key in ("K-a", "K-b"):
        token = env.token("issue_credit_note", key, amount=eur("1150.00"))
        calls.append(
            env.call(
                "issue_credit_note",
                await env.credit_args(key, eur("1150.00"), version=version, token=token),
            )
        )
    results = await asyncio.gather(*calls)
    ok = [r for r in results if not r.is_error]
    failed = [r for r in results if r.is_error]
    assert len(ok) == 1 and len(failed) == 1
    error = failed[0].structured_content["error"]
    assert error["type"] == "Conflict"
    new_version = await env.version()
    assert new_version != version
    assert error["details"]["current_version"] == new_version
    assert len(await env.credit_notes()) == 1


async def test_concurrent_writes_on_different_orders_both_succeed(env: WriteEnv) -> None:
    results = await asyncio.gather(
        env.call("issue_credit_note", await env.credit_args("K-1", eur("96.00"), so_no=SO)),
        env.call("issue_credit_note", await env.credit_args("K-2", eur("96.00"), so_no=SO_2)),
    )
    assert [r.is_error for r in results] == [False, False]
    assert len(await env.credit_notes(SO)) == 1 and len(await env.credit_notes(SO_2)) == 1


# --- write_audit ----
async def test_executed_auto_write_appends_one_audit_entry(env: WriteEnv) -> None:
    claim_id = await env.open_claim("K-claim", qty=12)
    before = len(env.audit())
    await env.ok(
        "issue_credit_note", await env.credit_args("K-auto", eur("96.00"), claim_id=claim_id)
    )
    entries = env.audit()
    assert len(entries) == before + 1
    entry = entries[-1]
    assert entry.tool == "issue_credit_note" and entry.outcome == "ok"
    assert entry.policy_version == _policy_version("claims_refunds")
    assert "CLM-AUTO-BAND-USD200" in entry.rule_ids
    assert entry.jti is None  # auto-approved: no token


async def test_executed_token_write_records_the_jti(env: WriteEnv) -> None:
    jti = "11111111-2222-3333-4444-555555555555"
    token = env.token("issue_credit_note", "K-tok", amount=eur("1150.00"), jti=jti)
    before = len(env.audit())
    await env.ok("issue_credit_note", await env.credit_args("K-tok", eur("1150.00"), token=token))
    entries = env.audit()
    assert len(entries) == before + 1
    entry = entries[-1]
    assert (entry.tool, entry.outcome, entry.jti) == ("issue_credit_note", "ok", jti)
    assert "REF-SUPERVISOR-BAND" in entry.rule_ids
    assert entry.policy_version == _policy_version("claims_refunds")


@pytest.mark.parametrize(
    ("scenario", "outcome"),
    [("no_token", "Unauthorized"), ("stale", "Conflict"), ("cap", "PolicyRejected")],
)
async def test_each_refused_write_appends_exactly_one_audit_entry(
    tmp_path: Path, scenario: str, outcome: str
) -> None:
    env = WriteEnv(tmp_path, existing_credit_minor=1_750_000 if scenario == "cap" else 0)
    version = "1" if scenario == "stale" else None
    token = (
        env.token("issue_credit_note", "K-r", amount=eur("1150.00"))
        if scenario != "no_token"
        else None
    )
    args = await env.credit_args("K-r", eur("1150.00"), version=version, token=token)
    before = len(env.audit())
    error = await env.err("issue_credit_note", args)
    assert error["type"] == outcome
    entries = env.audit()
    assert len(entries) == before + 1
    entry = entries[-1]
    assert entry.tool == "issue_credit_note" and entry.outcome == outcome
    if scenario == "cap":
        assert "REF-CUMULATIVE-CAP" in entry.rule_ids
    if scenario == "no_token":
        assert entry.jti is None
        assert "REF-SUPERVISOR-BAND" in entry.rule_ids


async def test_failed_erp_write_is_audited_with_the_error_type(env: WriteEnv) -> None:
    from common.errors import Unavailable
    from fakes.mcp_write_env import fail_write

    token = env.token("issue_credit_note", "K-f", amount=eur("1150.00"), jti="jti-failed")
    fail_write(env.erp, "create_credit_note", Unavailable("erp timeout", retryable=True))
    before = len(env.audit())
    await env.err("issue_credit_note", await env.credit_args("K-f", eur("1150.00"), token=token))
    entries = env.audit()
    assert len(entries) == before + 1
    assert entries[-1].outcome == "Unavailable" and entries[-1].jti == "jti-failed"
