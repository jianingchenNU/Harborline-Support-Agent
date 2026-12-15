"""FakeErpAdapter write methods: version checks, validation, nothing-written guarantees (M1.5)."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from common.errors import Conflict, NotFound, Unavailable, ValidationError
from common.money import Money
from erp_gateway.models import ClaimLineInput, LineChange, RmaLineInput
from fakes.erp_builders import idem_key, maybe_await, state

B = "B-10421"
SO = "SO-2026-01842"  # SHIPPED, EUR, paid 1,100,000
B2 = "B-20001"
SO2 = "SO-2026-02001"  # IN_PRODUCTION, GBP, 1 line P-100 x10
OTHER = "B-30001"


def eur(minor: int) -> Money:
    return Money(amount_minor=minor, currency="EUR")


async def snapshot(erp: Any, buyer: str, so: str) -> tuple[Any, Any, Any, Any]:
    return (
        await erp.get_order(buyer, so),
        await erp.get_invoices(buyer, so),
        await erp.get_refund_history(buyer, so),
        await erp.get_claims(buyer, so),
    )


Write = Callable[[Any, str, str, str], Awaitable[Any]]


async def _lines(e: Any, b: str, so: str, v: str) -> Any:
    return await e.change_order_lines(
        b,
        so,
        expected_version=v,
        changes=[LineChange(sku="P-100", new_qty=5)],
        idempotency_key=idem_key(),
    )


async def _cancel(e: Any, b: str, so: str, v: str) -> Any:
    return await e.cancel_order(
        b, so, expected_version=v, reason_code="buyer_request", idempotency_key=idem_key()
    )


async def _credit(e: Any, b: str, so: str, v: str) -> Any:
    return await e.create_credit_note(
        b, so, expected_version=v, amount=eur(100), reason="r", idempotency_key=idem_key()
    )


async def _refund(e: Any, b: str, so: str, v: str) -> Any:
    return await e.create_refund(
        b, so, expected_version=v, amount=eur(100), reason="r", idempotency_key=idem_key()
    )


async def _rma(e: Any, b: str, so: str, v: str) -> Any:
    return await e.create_rma(
        b,
        so,
        expected_version=v,
        lines=[RmaLineInput(sku="P-100", qty=1)],
        reason_code="damaged",
        idempotency_key=idem_key(),
    )


# a pre-shipment GBP order for line/cancel, EUR order for money; each uses its own order
VERSIONED: list[tuple[str, Write, str, str]] = [
    ("change_order_lines", _lines, B2, SO2),
    ("cancel_order", _cancel, B2, SO2),
    ("create_credit_note", _credit, B, SO),
    ("create_refund", _refund, B, SO),
    ("create_rma", _rma, B, SO),
]
_ids = [v[0] for v in VERSIONED]


@pytest.mark.parametrize(("name", "write", "buyer", "so"), VERSIONED, ids=_ids)
async def test_stale_version_conflicts_and_writes_nothing(
    erp: Any, name: str, write: Write, buyer: str, so: str
) -> None:
    before = await snapshot(erp, buyer, so)
    current = before[0].version
    with pytest.raises(Conflict) as exc:
        await write(erp, buyer, so, "v-old")
    assert exc.value.details["current_version"] == current
    assert await snapshot(erp, buyer, so) == before


@pytest.mark.parametrize(("name", "write", "buyer", "so"), VERSIONED, ids=_ids)
async def test_other_buyer_gets_not_found_and_nothing_is_written(
    erp: Any, name: str, write: Write, buyer: str, so: str
) -> None:
    before = await snapshot(erp, buyer, so)
    with pytest.raises(NotFound):
        await write(erp, OTHER, so, before[0].version)
    assert await snapshot(erp, buyer, so) == before


@pytest.mark.parametrize(("name", "write", "buyer", "so"), VERSIONED, ids=_ids)
async def test_successful_write_changes_the_version(
    erp: Any, name: str, write: Write, buyer: str, so: str
) -> None:
    v0 = (await erp.get_order(buyer, so)).version
    await write(erp, buyer, so, v0)
    assert (await erp.get_order(buyer, so)).version != v0


# --- change_order_lines ---------------------------------------------------------------------
async def test_change_order_lines_updates_quantity_and_total(erp: Any) -> None:
    v = (await erp.get_order(B2, SO2)).version
    out = await erp.change_order_lines(
        B2,
        SO2,
        expected_version=v,
        changes=[LineChange(sku="P-100", new_qty=20)],
        idempotency_key=idem_key(),
    )
    assert out.lines[0].qty == 20
    assert out.total == Money(amount_minor=200000, currency="GBP")
    assert out.version != v
    assert await erp.get_order(B2, SO2) == out


async def test_change_order_lines_unknown_sku_is_rejected(erp: Any) -> None:
    before = await snapshot(erp, B2, SO2)
    with pytest.raises(ValidationError):
        await erp.change_order_lines(
            B2,
            SO2,
            expected_version=before[0].version,
            changes=[LineChange(sku="NOPE", new_qty=1)],
            idempotency_key=idem_key(),
        )
    assert await snapshot(erp, B2, SO2) == before


async def test_change_order_lines_rejected_from_ready_to_ship_on(erp: Any) -> None:
    await maybe_await(erp.set_order_state(SO2, state(picking="assigned")))
    v = (await erp.get_order(B2, SO2)).version
    with pytest.raises(ValidationError):
        await erp.change_order_lines(
            B2,
            SO2,
            expected_version=v,
            changes=[LineChange(sku="P-100", new_qty=1)],
            idempotency_key=idem_key(),
        )


async def test_change_order_lines_rejected_on_cancelled_and_shipped(erp: Any) -> None:
    for buyer, so in ((B, "SO-2026-01500"), (B, SO)):
        v = (await erp.get_order(buyer, so)).version
        with pytest.raises(ValidationError):
            await erp.change_order_lines(
                buyer,
                so,
                expected_version=v,
                changes=[LineChange(sku="P-100", new_qty=1)],
                idempotency_key=idem_key(),
            )


# --- cancel_order ---------------------------------------------------------------------------
async def test_cancel_order(erp: Any) -> None:
    v = (await erp.get_order(B2, SO2)).version
    out = await erp.cancel_order(
        B2, SO2, expected_version=v, reason_code="buyer_request", idempotency_key=idem_key()
    )
    assert out.status == "CANCELLED"
    assert (await erp.get_order(B2, SO2)).status == "CANCELLED"


async def test_cancel_shipped_order_is_rejected(erp: Any) -> None:
    before = await snapshot(erp, B, SO)
    with pytest.raises(ValidationError):
        await erp.cancel_order(
            B, SO, expected_version=before[0].version, reason_code="x", idempotency_key=idem_key()
        )
    assert await snapshot(erp, B, SO) == before


# --- credit notes / refunds -----------------------------------------------------------------
async def test_create_credit_note(erp: Any) -> None:
    order = await erp.get_order(B, SO)
    res = await erp.create_credit_note(
        B,
        SO,
        expected_version=order.version,
        amount=eur(115000),
        reason="short shipment",
        idempotency_key=idem_key(),
    )
    assert res.amount == eur(115000)
    assert res.number
    assert res.credit_note_id
    assert res.order_version != order.version
    after = await erp.get_order(B, SO)
    assert after.version == res.order_version
    assert after.refunded == eur(115000)
    invoices = await erp.get_invoices(B, SO)
    credit = [i for i in invoices if i.kind == "credit_note"]
    assert len(credit) == 1
    assert credit[0].amount == eur(115000)
    assert res.invoice_number in {i.number for i in invoices if i.kind == "invoice"}


async def test_credit_note_cannot_exceed_paid_in_total(erp: Any) -> None:
    v = (await erp.get_order(B, SO)).version
    res = await erp.create_credit_note(
        B, SO, expected_version=v, amount=eur(1000000), reason="r", idempotency_key=idem_key()
    )
    before = await snapshot(erp, B, SO)
    with pytest.raises(ValidationError):
        await erp.create_credit_note(
            B,
            SO,
            expected_version=res.order_version,
            amount=eur(100001),
            reason="r",
            idempotency_key=idem_key(),
        )
    assert await snapshot(erp, B, SO) == before
    # the exact remainder is allowed
    await erp.create_credit_note(
        B,
        SO,
        expected_version=res.order_version,
        amount=eur(100000),
        reason="r",
        idempotency_key=idem_key(),
    )


@pytest.mark.parametrize(
    "amount",
    [
        Money(amount_minor=0, currency="EUR"),
        Money(amount_minor=-100, currency="EUR"),
        Money(amount_minor=100, currency="USD"),
        Money(amount_minor=1100001, currency="EUR"),
    ],
    ids=["zero", "negative", "wrong-currency", "above-paid"],
)
@pytest.mark.parametrize("kind", ["credit_note", "refund"])
async def test_invalid_money_amounts_are_rejected_without_writing(
    erp: Any, kind: str, amount: Money
) -> None:
    before = await snapshot(erp, B, SO)
    method = erp.create_credit_note if kind == "credit_note" else erp.create_refund
    with pytest.raises(ValidationError):
        await method(
            B,
            SO,
            expected_version=before[0].version,
            amount=amount,
            reason="r",
            idempotency_key=idem_key(),
        )
    assert await snapshot(erp, B, SO) == before


async def test_create_refund_is_listed_and_counted(erp: Any) -> None:
    v = (await erp.get_order(B, SO)).version
    refund = await erp.create_refund(
        B, SO, expected_version=v, amount=eur(5000), reason="goodwill", idempotency_key=idem_key()
    )
    assert refund.kind == "refund"
    assert refund.amount == eur(5000)
    assert refund.reason == "goodwill"
    assert [r.refund_id for r in await erp.get_refund_history(B, SO)] == [refund.refund_id]
    assert (await erp.get_order(B, SO)).refunded == eur(5000)


async def test_refunded_total_counts_credit_notes_and_refunds_together(erp: Any) -> None:
    v = (await erp.get_order(B, SO)).version
    res = await erp.create_credit_note(
        B, SO, expected_version=v, amount=eur(600000), reason="r", idempotency_key=idem_key()
    )
    with pytest.raises(ValidationError):
        await erp.create_refund(
            B,
            SO,
            expected_version=res.order_version,
            amount=eur(500001),
            reason="r",
            idempotency_key=idem_key(),
        )


# --- RMA ------------------------------------------------------------------------------------
async def test_create_rma(erp: Any) -> None:
    v = (await erp.get_order(B, SO)).version
    rma = await erp.create_rma(
        B,
        SO,
        expected_version=v,
        lines=[RmaLineInput(sku="P-100", qty=5)],
        reason_code="damaged",
        idempotency_key=idem_key(),
    )
    assert rma.so_no == SO
    assert rma.lines == [RmaLineInput(sku="P-100", qty=5)]
    assert rma.order_version == (await erp.get_order(B, SO)).version != v


async def test_create_rma_unknown_sku_is_rejected(erp: Any) -> None:
    before = await snapshot(erp, B, SO)
    with pytest.raises(ValidationError):
        await erp.create_rma(
            B,
            SO,
            expected_version=before[0].version,
            lines=[RmaLineInput(sku="NOPE", qty=1)],
            reason_code="damaged",
            idempotency_key=idem_key(),
        )
    assert await snapshot(erp, B, SO) == before


# --- claims ---------------------------------------------------------------------------------
async def test_create_claim_sums_line_amounts(erp: Any) -> None:
    claim = await erp.create_claim(
        B,
        SO,
        claim_type="damage",
        lines=[
            ClaimLineInput(sku="P-100", qty_affected=3, amount=eur(15000)),
            ClaimLineInput(sku="P-200", qty_affected=1, amount=eur(3000)),
        ],
        description="cracked in transit",
        idempotency_key=idem_key(),
    )
    assert (claim.so_no, claim.claim_type) == (SO, "damage")
    assert claim.amount == eur(18000)
    assert claim.status in {"draft", "submitted"}
    assert [c.claim_id for c in await erp.get_claims(B, SO)] == [claim.claim_id]


async def test_create_claim_without_amounts_is_zero(erp: Any) -> None:
    claim = await erp.create_claim(
        B,
        SO,
        claim_type="shortage",
        lines=[ClaimLineInput(sku="P-100", qty_affected=2)],
        description="two short",
        idempotency_key=idem_key(),
    )
    assert claim.amount == eur(0)


async def test_create_claim_rejects_sku_not_on_order_and_other_buyer(erp: Any) -> None:
    with pytest.raises(ValidationError):
        await erp.create_claim(
            B,
            SO,
            claim_type="damage",
            lines=[ClaimLineInput(sku="P-300", qty_affected=1)],
            description="d",
            idempotency_key=idem_key(),
        )
    with pytest.raises(NotFound):
        await erp.create_claim(
            OTHER,
            SO,
            claim_type="damage",
            lines=[ClaimLineInput(sku="P-100", qty_affected=1)],
            description="d",
            idempotency_key=idem_key(),
        )
    assert await erp.get_claims(B, SO) == []


# --- documents / contacts -------------------------------------------------------------------
async def test_register_document_sent(erp: Any) -> None:
    when = (await erp.get_order(B, SO)).created_at.replace(year=2026, month=12, day=1)
    doc = await erp.register_document_sent(
        B,
        SO,
        doc_id="DOC-1842-CI",
        to_email="anna.larsen@nordhavn.example",
        sent_at=when,
        idempotency_key=idem_key(),
    )
    assert (doc.doc_id, doc.sent_to, doc.sent_at) == (
        "DOC-1842-CI",
        "anna.larsen@nordhavn.example",
        when,
    )
    assert (await erp.list_documents(B, SO))[0].sent_to == "anna.larsen@nordhavn.example"


async def test_register_document_sent_requires_verified_contact_of_the_buyer(erp: Any) -> None:
    when = (await erp.get_order(B, SO)).created_at
    for email in ("someone@elsewhere.example", "oliver@kensington.example", "x@y.example"):
        with pytest.raises(ValidationError):
            await erp.register_document_sent(
                B,
                SO,
                doc_id="DOC-1842-CI",
                to_email=email,
                sent_at=when,
                idempotency_key=idem_key(),
            )
    assert (await erp.list_documents(B, SO))[0].sent_at is None


async def test_register_document_sent_rejects_a_document_of_another_order(erp: Any) -> None:
    when = (await erp.get_order(B, SO)).created_at
    with pytest.raises((NotFound, ValidationError)):
        await erp.register_document_sent(
            B,
            SO,
            doc_id="DOC-2001-PI",
            to_email="anna.larsen@nordhavn.example",
            sent_at=when,
            idempotency_key=idem_key(),
        )


async def test_update_contact(erp: Any) -> None:
    c = await erp.update_contact(
        B, "C-10421-1", name="Anna L.", phone="+45 1234", role="Buyer", idempotency_key=idem_key()
    )
    assert (c.name, c.phone, c.role) == ("Anna L.", "+45 1234", "Buyer")
    assert c.email == "anna.larsen@nordhavn.example"
    partial = await erp.update_contact(B, "C-10421-1", phone="+45 9999", idempotency_key=idem_key())
    assert (partial.name, partial.phone, partial.role) == ("Anna L.", "+45 9999", "Buyer")


async def test_update_contact_cannot_change_email_or_cross_buyers(erp: Any) -> None:
    assert "email" not in inspect.signature(erp.update_contact).parameters
    with pytest.raises(NotFound):
        await erp.update_contact(B2, "C-10421-1", name="Hacker", idempotency_key=idem_key())
    assert (await erp.find_contact_by_email("anna.larsen@nordhavn.example")).name == "Anna Larsen"


# --- concurrency and injected failures ------------------------------------------------------
async def test_concurrent_writes_with_the_same_version_serialize(erp: Any) -> None:
    v = (await erp.get_order(B, SO)).version

    async def attempt() -> Any:
        return await erp.create_credit_note(
            B, SO, expected_version=v, amount=eur(115000), reason="r", idempotency_key=idem_key()
        )

    results = await asyncio.gather(attempt(), attempt(), return_exceptions=True)
    ok = [r for r in results if not isinstance(r, BaseException)]
    bad = [r for r in results if isinstance(r, BaseException)]
    assert len(ok) == 1
    assert len(bad) == 1
    assert isinstance(bad[0], Conflict)
    assert bad[0].details["current_version"] == ok[0].order_version
    assert (await erp.get_order(B, SO)).refunded == eur(115000)


async def test_fail_next_on_a_write_writes_nothing(erp: Any) -> None:
    before = await snapshot(erp, B, SO)
    erp.fail_next(Unavailable("timeout"))
    with pytest.raises(Unavailable):
        await erp.create_credit_note(
            B,
            SO,
            expected_version=before[0].version,
            amount=eur(100),
            reason="r",
            idempotency_key=idem_key(),
        )
    assert await snapshot(erp, B, SO) == before
