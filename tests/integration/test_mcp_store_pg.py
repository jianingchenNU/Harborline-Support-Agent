# ruff: noqa: PT018
"""commerce_mcp.store.PgMcpStore against the dev Postgres (role/schema `mcp`).

Needs `make up` + `make migrate` (the commerce-mcp migration applied) and MCP_DATABASE_URL in .env
(read through common.config.Settings). Same semantics as
tests/unit/commerce_mcp/test_store_memory.py, plus the guarantees only Postgres gives: jti
primary key under concurrency, append-only write_audit (trigger), and the
session-level advisory entity lock across separate connections. Assumes PgMcpStore(engine)."""

from __future__ import annotations

import asyncio
import importlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from common.config import Settings
from common.db import create_engine

pytestmark = pytest.mark.integration

NOW = datetime.now(UTC)


def _mod() -> Any:
    return importlib.import_module("commerce_mcp.store")


def _url() -> str:
    secret = Settings().mcp_database_url  # pyright: ignore[reportCallIssue]
    if secret is None:
        pytest.fail("MCP_DATABASE_URL is not configured (.env; run `make up`, `make migrate`)")
    return secret.get_secret_value()


def _u() -> str:
    return uuid.uuid4().hex[:12]


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    eng = create_engine(_url())
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
def store(engine: AsyncEngine) -> Any:
    return _mod().PgMcpStore(engine)


def audit(**over: Any) -> Any:
    base: dict[str, Any] = {
        "at": NOW,
        "tool": "issue_credit_note",
        "tier": "R3",
        "acting_buyer_id": f"B-{_u()}",
        "ticket_id": "T-1",
        "idempotency_key": f"k-{_u()}",
        "entity_type": "sale.order",
        "entity_id": "SO-2026-01842",
        "outcome": "ok",
        "error_type": None,
        "decision": "auto_approve",
        "policy_id": "claims_refunds",
        "policy_version": "1+abc",
        "rule_ids": ["R1"],
        "approvers": [],
        "jti": None,
        "apr_id": None,
        "amount_minor": 1000,
        "currency": "USD",
    }
    base.update(over)
    return _mod().AuditEntry(**base)


async def test_begin_complete_get(store: Any) -> None:
    key, jti = f"k-{_u()}", f"j-{_u()}"
    assert await store.get_idempotency(key) is None
    await store.begin_write(key=key, tool="issue_refund", payload_hash="h1", jti=jti, apr_id="A1")
    rec = await store.get_idempotency(key)
    assert rec.status == "pending" and rec.result is None and rec.payload_hash == "h1"
    assert rec.tool == "issue_refund" and rec.created_at.tzinfo is not None
    await store.complete_write(key, {"refund_id": "R-1", "amount": {"amount_minor": 5}})
    rec = await store.get_idempotency(key)
    assert rec.status == "completed"
    assert rec.result == {"refund_id": "R-1", "amount": {"amount_minor": 5}}


async def test_begin_write_stores_the_original_decision(store: Any) -> None:
    key, other = f"k-{_u()}", f"k-{_u()}"
    await store.begin_write(
        key=key, tool="issue_credit_note", payload_hash="h", jti=None, apr_id=None,
        decision="auto_approve",
    )  # fmt: skip
    await store.begin_write(key=other, tool="t", payload_hash="h", jti=None, apr_id=None)
    assert (await store.get_idempotency(key)).decision == "auto_approve"
    assert (await store.get_idempotency(other)).decision is None
    await store.complete_write(key, {"ok": True})
    assert (await store.get_idempotency(key)).decision == "auto_approve"  # survives completion


async def test_jti_reuse_leaves_no_pending_row(store: Any) -> None:
    jti = f"j-{_u()}"
    await store.begin_write(key=f"k-{_u()}", tool="t", payload_hash="h", jti=jti, apr_id="A")
    second = f"k-{_u()}"
    with pytest.raises(_mod().JtiAlreadyUsed):
        await store.begin_write(key=second, tool="t", payload_hash="h", jti=jti, apr_id="A")
    assert await store.get_idempotency(second) is None


async def test_duplicate_key_leaves_jti_unused(store: Any) -> None:
    key, jti = f"k-{_u()}", f"j-{_u()}"
    await store.begin_write(key=key, tool="t", payload_hash="h", jti=None, apr_id=None)
    with pytest.raises(_mod().IdempotencyKeyExists):
        await store.begin_write(key=key, tool="t", payload_hash="h", jti=jti, apr_id="A")
    await store.begin_write(key=f"k-{_u()}", tool="t", payload_hash="h", jti=jti, apr_id="A")


async def test_concurrent_same_jti_exactly_one_wins(engine: AsyncEngine) -> None:
    mod = _mod()
    stores = [mod.PgMcpStore(engine) for _ in range(6)]
    jti = f"j-{_u()}"
    results = await asyncio.gather(
        *(
            s.begin_write(key=f"k-{_u()}", tool="t", payload_hash="h", jti=jti, apr_id="A")
            for s in stores
        ),
        return_exceptions=True,
    )
    assert sum(r is None for r in results) == 1
    assert sum(isinstance(r, mod.JtiAlreadyUsed) for r in results) == 5


async def test_auto_approved_total_filters(store: Any) -> None:
    buyer = f"B-{_u()}"
    since = NOW - timedelta(days=30)
    await store.append_audit(audit(acting_buyer_id=buyer, amount_minor=1000))
    await store.append_audit(audit(acting_buyer_id=buyer, amount_minor=250))
    await store.append_audit(audit(amount_minor=7777))  # other buyer
    await store.append_audit(
        audit(acting_buyer_id=buyer, amount_minor=5000, at=since - timedelta(days=1))
    )
    await store.append_audit(audit(acting_buyer_id=buyer, amount_minor=4000, decision="approve"))
    await store.append_audit(
        audit(acting_buyer_id=buyer, amount_minor=3000, outcome="error", error_type="Unavailable")
    )
    await store.append_audit(audit(acting_buyer_id=buyer, amount_minor=None, currency=None))
    got = await store.auto_approved_total(buyer, since)
    assert sorted((m.amount_minor, m.currency) for m in got) == [(250, "USD"), (1000, "USD")]
    assert await store.auto_approved_total(f"B-{_u()}", since) == []


async def test_claim_evidence_count_dedupes(store: Any) -> None:
    claim = f"CLM-{_u()}"
    assert await store.claim_evidence_count(claim) == 0
    await store.record_claim_evidence(claim, ["s3://a", "s3://b"])
    await store.record_claim_evidence(claim, ["s3://b", "s3://c", "s3://c"])
    assert await store.claim_evidence_count(claim) == 3


async def test_write_audit_is_append_only(store: Any, engine: AsyncEngine) -> None:
    key = f"k-{_u()}"
    await store.append_audit(audit(idempotency_key=key))
    async with engine.begin() as conn:
        n = (
            await conn.execute(
                text("SELECT count(*) FROM mcp.write_audit WHERE idempotency_key = :k"), {"k": key}
            )
        ).scalar_one()
    assert n == 1
    with pytest.raises(DBAPIError):
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE mcp.write_audit SET outcome = 'tampered' WHERE idempotency_key = :k"),
                {"k": key},
            )
    with pytest.raises(DBAPIError):
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM mcp.write_audit WHERE idempotency_key = :k"), {"k": key}
            )
    async with engine.begin() as conn:
        outcome = (
            await conn.execute(
                text("SELECT outcome FROM mcp.write_audit WHERE idempotency_key = :k"), {"k": key}
            )
        ).scalar_one()
    assert outcome == "ok"


async def test_entity_lock_serializes_across_engines() -> None:
    mod = _mod()
    eng1, eng2 = create_engine(_url()), create_engine(_url())
    s1, s2 = mod.PgMcpStore(eng1), mod.PgMcpStore(eng2)
    entity = f"SO-LOCK-{_u()}"
    events: list[str] = []
    first_in, release = asyncio.Event(), asyncio.Event()

    async def first() -> None:
        async with s1.entity_lock("sale.order", entity):
            events.append("first-in")
            first_in.set()
            await release.wait()
            events.append("first-out")

    async def second() -> None:
        await first_in.wait()
        async with s2.entity_lock("sale.order", entity):
            events.append("second-in")

    try:
        t1, t2 = asyncio.create_task(first()), asyncio.create_task(second())
        await first_in.wait()
        await asyncio.sleep(0.5)
        assert events == ["first-in"]
        release.set()
        await asyncio.wait_for(asyncio.gather(t1, t2), 10)
        assert events == ["first-in", "first-out", "second-in"]
    finally:
        await eng1.dispose()
        await eng2.dispose()


async def test_entity_lock_does_not_block_other_entities(store: Any) -> None:
    a, b = f"SO-A-{_u()}", f"SO-B-{_u()}"
    async with store.entity_lock("sale.order", a):
        async with asyncio.timeout(5):
            async with store.entity_lock("sale.order", b):
                pass


async def test_entity_lock_released_when_body_raises() -> None:
    mod = _mod()
    eng1, eng2 = create_engine(_url()), create_engine(_url())
    entity = f"SO-RAISE-{_u()}"
    try:
        with pytest.raises(RuntimeError):
            async with mod.PgMcpStore(eng1).entity_lock("sale.order", entity):
                raise RuntimeError("boom")
        async with asyncio.timeout(5):
            async with mod.PgMcpStore(eng2).entity_lock("sale.order", entity):
                pass
    finally:
        await eng1.dispose()
        await eng2.dispose()


# --- M2 gate G4: pending auto-approved writes are reservations ---------------------------------
async def _reserve(store: Any, buyer: str, minor: int, *, decision: str = "auto_approve") -> str:
    from common.money import Money

    key = f"k-{_u()}"
    await store.begin_write(
        key=key,
        tool="issue_credit_note",
        payload_hash="h",
        jti=None,
        apr_id=None,
        decision=decision,
        buyer_id=buyer,
        amount=Money(amount_minor=minor, currency="USD"),
    )
    return key


async def test_a_pending_auto_approved_write_is_counted_as_reserved(store: Any) -> None:
    buyer = f"B-{_u()}"
    since = NOW - timedelta(days=30)
    await _reserve(store, buyer, 1000)
    await _reserve(store, buyer, 250)
    await _reserve(store, buyer, 9999, decision="needs_approval")
    await _reserve(store, f"B-{_u()}", 7777)
    got = await store.auto_approved_total(buyer, since)
    assert sorted(m.amount_minor for m in got) == [250, 1000]


async def test_a_completed_audited_write_is_not_counted_twice(store: Any) -> None:
    buyer = f"B-{_u()}"
    key = await _reserve(store, buyer, 1000)
    await store.complete_write(
        key,
        {"ok": True},
        audit=audit(idempotency_key=key, acting_buyer_id=buyer, amount_minor=1000),
    )
    got = await store.auto_approved_total(buyer, NOW - timedelta(days=30))
    assert [m.amount_minor for m in got] == [1000]
    await store.append_audit(audit(acting_buyer_id=buyer, amount_minor=300))  # another key
    got = await store.auto_approved_total(buyer, NOW - timedelta(days=30))
    assert sorted(m.amount_minor for m in got) == [300, 1000]


# --- M2 gate G5: completion and audit are one transaction --------------------------------------
async def _audit_count(engine: AsyncEngine, key: str) -> int:
    async with engine.connect() as conn:
        return int(
            (
                await conn.execute(
                    text("SELECT count(*) FROM mcp.write_audit WHERE idempotency_key = :k"),
                    {"k": key},
                )
            ).scalar_one()
        )


async def test_complete_write_with_an_audit_entry_writes_both(
    store: Any, engine: AsyncEngine
) -> None:
    key = f"k-{_u()}"
    await store.begin_write(key=key, tool="issue_credit_note", payload_hash="h", jti=None,
                            apr_id=None)  # fmt: skip
    await store.complete_write(key, {"ok": True}, audit=audit(idempotency_key=key))
    assert (await store.get_idempotency(key)).status == "completed"
    assert await _audit_count(engine, key) == 1


async def test_a_failing_audit_insert_rolls_the_completion_back(
    store: Any, engine: AsyncEngine
) -> None:
    key = f"k-{_u()}"
    await store.begin_write(key=key, tool="issue_credit_note", payload_hash="h", jti=None,
                            apr_id=None)  # fmt: skip
    broken = audit(idempotency_key=key, amount_minor=2**70)  # does not fit a bigint column
    with pytest.raises(Exception):  # noqa: B017,PT011 - the driver's DataError
        await store.complete_write(key, {"ok": True}, audit=broken)
    rec = await store.get_idempotency(key)
    assert rec.status == "pending" and rec.result is None  # rolled back with the audit insert
    assert await _audit_count(engine, key) == 0
    await store.complete_write(key, {"ok": True}, audit=audit(idempotency_key=key))
    assert (await store.get_idempotency(key)).status == "completed"
    assert await _audit_count(engine, key) == 1


# --- M2 gate G4: two concurrent auto-approved credits of one buyer (Postgres locks) -------------
async def test_concurrent_auto_credits_of_one_buyer_on_two_orders_execute_exactly_once(
    engine: AsyncEngine, tmp_path: Any
) -> None:
    from fakes.mcp_write_env import SO, SO_2, WriteEnv, eur

    buyer = f"B-PG{_u()}"  # a fresh buyer: the 30-day audit lives in the shared schema
    env = WriteEnv(
        tmp_path,
        store=_mod().PgMcpStore(engine),
        buyer=buyer,
        auto_execute={"issue_credit_note"},
    )
    run = _u()

    async def args(so: str, key: str) -> dict[str, Any]:
        claim = await env.claim_for(so, eur("180.00"))  # USD 194.40; the 30-day cap is USD 600
        return await env.credit_args(f"{key}-{run}", eur("180.00"), so_no=so, claim_id=claim)

    for i in range(2):  # 388.80 used
        await env.ok("issue_credit_note", await args(SO, f"P{i}"))
    first, second = await asyncio.gather(
        env.call("issue_credit_note", await args(SO, "C1")),
        env.call("issue_credit_note", await args(SO_2, "C2")),
    )
    ok = [r for r in (first, second) if not r.is_error]
    failed = [r for r in (first, second) if r.is_error]
    assert len(ok) == 1 and len(failed) == 1
    assert failed[0].structured_content["error"]["type"] == "Unauthorized"
    total = await env.store.auto_approved_total(buyer, NOW - timedelta(days=30))
    assert len(total) == 3
    assert len(await env.credit_notes(SO)) + len(await env.credit_notes(SO_2)) == 3


# --- M2 gate G12: the runtime role cannot rewrite history ---------------------------------------
# Settings: MCP_DATABASE_URL = the runtime role `mcp_app`; MCP_MIGRATE_DATABASE_URL = the schema
# owner `mcp` (alembic). The destructive statements below only ever run after the engine has
# proven it is connected as `mcp_app` (they would succeed as the owner).
def _migrate_url() -> str:
    secret = getattr(Settings(), "mcp_migrate_database_url", None)  # pyright: ignore[reportCallIssue]
    if secret is None:
        pytest.fail("MCP_MIGRATE_DATABASE_URL (owner role `mcp`, for alembic) is not configured")
    return secret.get_secret_value()


async def test_the_runtime_and_the_migration_url_use_different_roles() -> None:
    runtime, owner = create_engine(_url()), create_engine(_migrate_url())
    try:
        async with runtime.connect() as conn:
            assert (await conn.execute(text("SELECT current_user"))).scalar_one() == "mcp_app"
        async with owner.connect() as conn:
            assert (await conn.execute(text("SELECT current_user"))).scalar_one() == "mcp"
    finally:
        await runtime.dispose()
        await owner.dispose()


@pytest.fixture
async def runtime_engine(engine: AsyncEngine) -> AsyncEngine:
    async with engine.connect() as conn:
        role = (await conn.execute(text("SELECT current_user"))).scalar_one()
    assert role == "mcp_app", f"MCP_DATABASE_URL must be the runtime role, not {role!r}"
    return engine


async def _refused(engine: AsyncEngine, sql: str, **params: Any) -> None:
    with pytest.raises(DBAPIError):
        async with engine.begin() as conn:
            await conn.execute(text(sql), params)


async def test_the_runtime_role_cannot_tamper_with_the_write_audit(
    runtime_engine: AsyncEngine,
) -> None:
    engine = runtime_engine
    store = _mod().PgMcpStore(engine)
    key = f"k-{_u()}"
    await store.append_audit(audit(idempotency_key=key))  # inserting is what it may do
    assert await _audit_count(engine, key) == 1
    for sql in (
        "UPDATE mcp.write_audit SET outcome = 'tampered' WHERE idempotency_key = :k",
        "DELETE FROM mcp.write_audit WHERE idempotency_key = :k",
        "TRUNCATE mcp.write_audit",
        "ALTER TABLE mcp.write_audit DISABLE TRIGGER ALL",
        "ALTER TABLE mcp.write_audit DISABLE TRIGGER USER",
        "DROP TABLE mcp.write_audit",
        "CREATE TABLE mcp.rogue (id int)",
    ):
        await _refused(engine, sql, **({"k": key} if ":k" in sql else {}))
    assert await _audit_count(engine, key) == 1
    async with engine.connect() as conn:
        outcome = (
            await conn.execute(
                text("SELECT outcome FROM mcp.write_audit WHERE idempotency_key = :k"), {"k": key}
            )
        ).scalar_one()
    assert outcome == "ok"


async def test_the_runtime_role_has_exactly_the_grants_the_store_needs(
    runtime_engine: AsyncEngine,
) -> None:
    engine = runtime_engine
    store = _mod().PgMcpStore(engine)
    key, jti = f"k-{_u()}", f"j-{_u()}"
    await store.begin_write(key=key, tool="t", payload_hash="h", jti=jti, apr_id="A")
    await store.complete_write(key, {"ok": True})  # UPDATE on idempotency_keys is allowed
    await store.record_claim_evidence(f"CLM-{_u()}", ["s3://a"])
    assert await store.is_jti_used(jti)
    # nothing else: no delete on idempotency keys, no update/delete on token uses and evidence
    await _refused(engine, "DELETE FROM mcp.idempotency_keys WHERE key = :k", k=key)
    await _refused(engine, "UPDATE mcp.approval_token_uses SET apr_id = 'x' WHERE jti = :j", j=jti)
    await _refused(engine, "DELETE FROM mcp.approval_token_uses WHERE jti = :j", j=jti)
    await _refused(engine, "UPDATE mcp.claim_evidence SET uri = 'x'")
    await _refused(engine, "DELETE FROM mcp.claim_evidence")
