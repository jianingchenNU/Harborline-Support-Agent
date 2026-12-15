"""FakeErpAdapter: timeout -> lookup -> no double apply (contracts/erp-integration.md §9).

`fail_after_commit(exc)` is the Fake's test hook for "the ERP committed but the caller saw a
timeout": the next write applies fully (business write + ledger row) and then raises `exc`.
commerce-mcp must then look the key up in the ledger before any retry.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from common.errors import Unavailable, ValidationError
from common.money import Money
from erp_gateway.models import ClaimLineInput, LineChange, RmaLineInput
from fakes.erp_backends import make_fake
from fakes.erp_builders import idem_key

B = "B-10421"
SO = "SO-2026-01842"  # SHIPPED, EUR, paid 1,100,000
B2 = "B-20001"
SO2 = "SO-2026-02001"  # IN_PRODUCTION, GBP, P-100 x10
SENT_AT = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)


def eur(minor: int) -> Money:
    return Money(amount_minor=minor, currency="EUR")


Call = Callable[[Any, str, str], Awaitable[Any]]  # (erp, idempotency_key, expected_version)
Effect = Callable[[Any], Awaitable[Any]]  # something that changes if the write is applied twice


async def _v(erp: Any, buyer: str, so: str) -> str:
    return str((await erp.get_order(buyer, so)).version)


@dataclass(frozen=True)
class Op:
    name: str
    call: Call
    effect: Effect
    buyer: str
    so: str


async def _claim(e: Any, k: str, v: str) -> Any:
    return await e.create_claim(
        B,
        SO,
        claim_type="damage",
        lines=[ClaimLineInput(sku="P-100", qty_affected=2, amount=eur(500))],
        description="cracked",
        idempotency_key=k,
    )


async def _doc(e: Any, k: str, v: str) -> Any:
    return await e.register_document_sent(
        B,
        SO,
        doc_id="DOC-1842-CI",
        to_email="anna.larsen@nordhavn.example",
        sent_at=SENT_AT,
        idempotency_key=k,
    )


async def _lines(e: Any, k: str, v: str) -> Any:
    return await e.change_order_lines(
        B2,
        SO2,
        expected_version=v,
        changes=[LineChange(sku="P-100", new_qty=25)],
        idempotency_key=k,
    )


async def _cancel(e: Any, k: str, v: str) -> Any:
    return await e.cancel_order(
        B2, SO2, expected_version=v, reason_code="buyer_request", idempotency_key=k
    )


async def _credit(e: Any, k: str, v: str) -> Any:
    return await e.create_credit_note(
        B, SO, expected_version=v, amount=eur(1000), reason="r", idempotency_key=k
    )


async def _refund(e: Any, k: str, v: str) -> Any:
    return await e.create_refund(
        B, SO, expected_version=v, amount=eur(1000), reason="r", idempotency_key=k
    )


async def _rma(e: Any, k: str, v: str) -> Any:
    return await e.create_rma(
        B,
        SO,
        expected_version=v,
        lines=[RmaLineInput(sku="P-100", qty=1)],
        reason_code="damaged",
        idempotency_key=k,
    )


async def _contact(e: Any, k: str, v: str) -> Any:
    return await e.update_contact(B, "C-10421-1", phone="+45 5555 0101", idempotency_key=k)


async def _fx_claims(e: Any) -> Any:
    return len(await e.get_claims(B, SO))


async def _fx_doc(e: Any) -> Any:
    return [(d.doc_id, d.sent_at, d.sent_to) for d in await e.list_documents(B, SO)]


async def _fx_order2(e: Any) -> Any:
    o = await e.get_order(B2, SO2)
    return (o.version, o.status, [(ln.sku, ln.qty) for ln in o.lines])


async def _fx_money(e: Any) -> Any:
    o = await e.get_order(B, SO)
    return (
        o.version,
        o.refunded,
        len(await e.get_invoices(B, SO)),
        len(await e.get_refund_history(B, SO)),
    )


async def _fx_contact(e: Any) -> Any:
    c = await e.find_contact_by_email("anna.larsen@nordhavn.example")
    return (c.phone, c.name)


OPS: list[Op] = [
    Op("create_claim", _claim, _fx_claims, B, SO),
    Op("register_document_sent", _doc, _fx_doc, B, SO),
    Op("change_order_lines", _lines, _fx_order2, B2, SO2),
    Op("cancel_order", _cancel, _fx_order2, B2, SO2),
    Op("create_credit_note", _credit, _fx_money, B, SO),
    Op("create_refund", _refund, _fx_money, B, SO),
    Op("create_rma", _rma, _fx_money, B, SO),
    Op("update_contact", _contact, _fx_contact, B, SO),
]


@pytest.fixture
def erp(tmp_path: Path) -> Any:
    return make_fake(tmp_path)[0]


@pytest.mark.parametrize("op", OPS, ids=[o.name for o in OPS])
async def test_timeout_then_lookup_then_retry_applies_exactly_once(erp: Any, op: Op) -> None:
    key = idem_key(op.name)
    version = await _v(erp, op.buyer, op.so)
    assert await erp.lookup_idempotency(key) is None
    baseline = await op.effect(erp)

    erp.fail_after_commit(Unavailable("ERP did not respond within 10 seconds"))
    with pytest.raises(Unavailable):
        await op.call(erp, key, version)

    record = await erp.lookup_idempotency(key)  # the ERP committed: the ledger says so
    assert record is not None
    assert record.key == key
    assert record.operation == op.name
    assert record.res_ids
    assert record.payload_hash
    applied = await op.effect(erp)
    assert applied != baseline  # the write really happened despite the timeout

    result = await op.call(erp, key, version)  # safe retry, same key, original expected_version
    assert result is not None
    assert await op.effect(erp) == applied  # nothing was applied a second time
    assert await erp.lookup_idempotency(key) == record  # ledger row untouched


@pytest.mark.parametrize("op", OPS, ids=[o.name for o in OPS])
async def test_fail_after_commit_is_one_shot(erp: Any, op: Op) -> None:
    erp.fail_after_commit(Unavailable("timeout"))
    with pytest.raises(Unavailable):
        await op.call(erp, idem_key(op.name), await _v(erp, op.buyer, op.so))
    # the hook is spent: a read and a new, valid write behave normally
    assert (await erp.get_order(op.buyer, op.so)).so_no == op.so
    other = await erp.get_order(B, SO)
    erp.fail_after_commit(Unavailable("again"))
    with pytest.raises(Unavailable):
        await erp.create_credit_note(
            B,
            SO,
            expected_version=other.version,
            amount=eur(100),
            reason="r",
            idempotency_key=idem_key(),
        )
    ok = await erp.create_credit_note(
        B,
        SO,
        expected_version=await _v(erp, B, SO),
        amount=eur(100),
        reason="r",
        idempotency_key=idem_key(),
    )
    assert ok.amount == eur(100)


async def test_fail_after_commit_does_not_fire_on_reads(erp: Any) -> None:
    erp.fail_after_commit(Unavailable("timeout"))
    assert (await erp.get_order(B, SO)).so_no == SO  # reads do not consume the hook
    with pytest.raises(Unavailable):
        await erp.update_contact(B, "C-10421-1", phone="+45 1", idempotency_key=idem_key())


async def test_fail_next_leaves_no_ledger_row_so_the_retry_is_safe(erp: Any) -> None:
    key = idem_key()
    erp.fail_next(Unavailable("ERP did not respond within 10 seconds"))
    with pytest.raises(Unavailable):
        await erp.update_contact(B, "C-10421-1", phone="+45 1", idempotency_key=key)
    assert await erp.lookup_idempotency(key) is None  # not applied -> retry with the same key
    c = await erp.update_contact(B, "C-10421-1", phone="+45 1", idempotency_key=key)
    assert c.phone == "+45 1"
    assert await erp.lookup_idempotency(key) is not None


async def test_the_retry_after_a_timeout_does_not_trip_the_reuse_check(erp: Any) -> None:
    key = idem_key()
    v = await _v(erp, B, SO)
    erp.fail_after_commit(Unavailable("timeout"))
    with pytest.raises(Unavailable):
        await erp.create_credit_note(
            B, SO, expected_version=v, amount=eur(700), reason="r", idempotency_key=key
        )
    with pytest.raises(ValidationError, match="idempotency_key_reuse"):
        await erp.create_credit_note(
            B, SO, expected_version=v, amount=eur(701), reason="r", idempotency_key=key
        )


async def test_concurrent_duplicates_with_the_same_key_write_once(erp: Any) -> None:
    import asyncio

    key = idem_key()
    v = await _v(erp, B, SO)

    async def attempt() -> Any:
        return await erp.create_credit_note(
            B, SO, expected_version=v, amount=eur(900), reason="r", idempotency_key=key
        )

    first, second = await asyncio.gather(attempt(), attempt())
    assert first.credit_note_id == second.credit_note_id
    assert (await erp.get_order(B, SO)).refunded == eur(900)
