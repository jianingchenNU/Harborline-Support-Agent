# ruff: noqa: PT018
"""commerce_mcp.store.InMemoryMcpStore (M2.3): the semantics PgMcpStore must match too.

API (design m23): begin_write(*, key, tool, payload_hash, jti, apr_id) atomically inserts the
pending idempotency row and the jti-use row (JtiAlreadyUsed / IdempotencyKeyExists leave nothing
behind); complete_write(key, result); get_idempotency(key) -> IdemRecord | None (key, tool,
payload_hash, status, result, created_at); append_audit(AuditEntry) (append-only);
auto_approved_total(buyer_id, since) -> list[Money]; record_claim_evidence / claim_evidence_count;
entity_lock(entity_type, entity_id) async context manager.

Assumed AuditEntry fields (write_audit columns): at, tool, tier, acting_buyer_id, ticket_id,
idempotency_key, entity_type, entity_id, outcome ("ok" | "error"), error_type, decision
("auto_approve" | "approve" | ...), policy_id, policy_version, rule_ids, approvers, jti, apr_id,
amount_minor, currency."""

from __future__ import annotations

import asyncio
import importlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from common.money import Money

NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)


def _store_mod() -> Any:
    return importlib.import_module("commerce_mcp.store")


@pytest.fixture
def store() -> Any:
    return _store_mod().InMemoryMcpStore()


def _u() -> str:
    return uuid.uuid4().hex[:12]


def audit(**over: Any) -> Any:
    base: dict[str, Any] = {
        "at": NOW,
        "tool": "issue_credit_note",
        "tier": "R3",
        "acting_buyer_id": "B-10421",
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
    return _store_mod().AuditEntry(**base)


async def test_begin_write_creates_pending_row(store: Any) -> None:
    key, jti = f"k-{_u()}", f"j-{_u()}"
    assert await store.get_idempotency(key) is None
    await store.begin_write(key=key, tool="issue_refund", payload_hash="h1", jti=jti, apr_id="A1")
    rec = await store.get_idempotency(key)
    assert rec.key == key and rec.tool == "issue_refund" and rec.payload_hash == "h1"
    assert rec.status == "pending" and rec.result is None
    assert rec.created_at.tzinfo is not None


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
    assert (await store.get_idempotency(key)).decision == "auto_approve"


async def test_audit_entry_recovered_defaults_to_false() -> None:
    assert audit().recovered is False
    assert audit(recovered=True).recovered is True


async def test_complete_write_stores_result(store: Any) -> None:
    key = f"k-{_u()}"
    await store.begin_write(key=key, tool="cancel_order", payload_hash="h", jti=None, apr_id=None)
    await store.complete_write(key, {"so_no": "SO-1", "status": "cancelled"})
    rec = await store.get_idempotency(key)
    assert rec.status == "completed"
    assert rec.result == {"so_no": "SO-1", "status": "cancelled"}


async def test_jti_reuse_raises_and_leaves_no_pending_row(store: Any) -> None:
    mod = _store_mod()
    jti = f"j-{_u()}"
    await store.begin_write(key=f"k-{_u()}", tool="t", payload_hash="h", jti=jti, apr_id="A")
    second = f"k-{_u()}"
    with pytest.raises(mod.JtiAlreadyUsed):
        await store.begin_write(key=second, tool="t", payload_hash="h", jti=jti, apr_id="A")
    assert await store.get_idempotency(second) is None


async def test_duplicate_key_raises_and_leaves_jti_unused(store: Any) -> None:
    mod = _store_mod()
    key = f"k-{_u()}"
    await store.begin_write(key=key, tool="t", payload_hash="h", jti=None, apr_id=None)
    fresh_jti = f"j-{_u()}"
    with pytest.raises(mod.IdempotencyKeyExists):
        await store.begin_write(key=key, tool="t", payload_hash="h", jti=fresh_jti, apr_id="A")
    # the jti was not burned by the failed attempt
    await store.begin_write(key=f"k-{_u()}", tool="t", payload_hash="h", jti=fresh_jti, apr_id="A")


async def test_write_without_jti_never_conflicts_on_jti(store: Any) -> None:
    for _ in range(2):
        await store.begin_write(
            key=f"k-{_u()}", tool="send_document", payload_hash="h", jti=None, apr_id=None
        )


async def test_concurrent_same_jti_exactly_one_wins(store: Any) -> None:
    mod = _store_mod()
    jti = f"j-{_u()}"
    results = await asyncio.gather(
        *(
            store.begin_write(key=f"k-{_u()}", tool="t", payload_hash="h", jti=jti, apr_id="A")
            for _ in range(5)
        ),
        return_exceptions=True,
    )
    wins = [r for r in results if r is None]
    losses = [r for r in results if isinstance(r, mod.JtiAlreadyUsed)]
    assert len(wins) == 1 and len(losses) == 4


async def test_audit_is_append_only_api(store: Any) -> None:
    public = {n for n in dir(store) if not n.startswith("_")}
    assert not {n for n in public if n.startswith(("update_audit", "delete_audit"))}
    await store.append_audit(audit())
    await store.append_audit(audit())


async def test_auto_approved_total_filters(store: Any) -> None:
    buyer = f"B-{_u()}"
    since = NOW - timedelta(days=30)
    await store.append_audit(audit(acting_buyer_id=buyer, amount_minor=1000))
    await store.append_audit(audit(acting_buyer_id=buyer, amount_minor=250))
    # excluded: other buyer, too old, not auto-approved, failed, no amount
    await store.append_audit(audit(acting_buyer_id="B-other", amount_minor=7777))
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


async def test_auto_approved_total_keeps_currencies_separate(store: Any) -> None:
    buyer = f"B-{_u()}"
    await store.append_audit(audit(acting_buyer_id=buyer, amount_minor=100, currency="USD"))
    await store.append_audit(audit(acting_buyer_id=buyer, amount_minor=200, currency="EUR"))
    got = await store.auto_approved_total(buyer, NOW - timedelta(days=1))
    assert {(m.amount_minor, m.currency) for m in got} == {(100, "USD"), (200, "EUR")}
    assert all(isinstance(m, Money) for m in got)


async def test_claim_evidence_count_dedupes(store: Any) -> None:
    claim = f"CLM-{_u()}"
    assert await store.claim_evidence_count(claim) == 0
    await store.record_claim_evidence(claim, ["s3://a", "s3://b"])
    await store.record_claim_evidence(claim, ["s3://b", "s3://c", "s3://c"])
    assert await store.claim_evidence_count(claim) == 3
    assert await store.claim_evidence_count(f"CLM-{_u()}") == 0


async def test_entity_lock_serializes_same_entity(store: Any) -> None:
    events: list[str] = []
    first_in, release = asyncio.Event(), asyncio.Event()

    async def first() -> None:
        async with store.entity_lock("sale.order", "SO-L1"):
            events.append("first-in")
            first_in.set()
            await release.wait()
            events.append("first-out")

    async def second() -> None:
        await first_in.wait()
        async with store.entity_lock("sale.order", "SO-L1"):
            events.append("second-in")

    t1, t2 = asyncio.create_task(first()), asyncio.create_task(second())
    await first_in.wait()
    await asyncio.sleep(0.05)
    assert events == ["first-in"]  # second is waiting
    release.set()
    await asyncio.wait_for(asyncio.gather(t1, t2), 2)
    assert events == ["first-in", "first-out", "second-in"]


async def test_entity_lock_does_not_block_other_entities(store: Any) -> None:
    async with store.entity_lock("sale.order", "SO-A"):
        async with asyncio.timeout(1):
            async with store.entity_lock("sale.order", "SO-B"):
                pass
            async with store.entity_lock("res.partner", "SO-A"):
                pass


async def test_entity_lock_released_when_body_raises(store: Any) -> None:
    with pytest.raises(RuntimeError):
        async with store.entity_lock("sale.order", "SO-R"):
            raise RuntimeError("boom")
    async with asyncio.timeout(1):
        async with store.entity_lock("sale.order", "SO-R"):
            pass
