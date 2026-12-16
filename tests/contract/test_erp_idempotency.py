"""ErpGateway idempotency ledger, contract suite (both adapters; Odoo leg marked `odoo`).

Every write takes a required `idempotency_key`. The ledger (Odoo: `harborline.idempotency.log`,
Fake: an in-memory twin) is written in the same transaction as the business write, so:
  - a duplicate (same key, same args) writes nothing and returns the original identity;
  - the same key with different args is `ValidationError(idempotency_key_reuse)`;
  - a failed write leaves no ledger row (so a retry with the same key is safe);
  - the ledger is checked BEFORE the version, so a retry after the order moved on still gets
    the stored result instead of a Conflict.

Odoo state is shared and persistent across runs: every test uses fresh uuid keys and asserts
relative changes only. Fixture orders as in test_erp_gateway.py (SO-2026-01842 for money,
claims, documents, contacts, RMA; SO-2026-02003 for line changes). `cancel_order` is destructive
in Odoo (one order, cancelled once by test_erp_gateway.py), so its idempotency is covered on
the Fake only (`fake_gateway`).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from common.errors import Conflict, ValidationError
from common.money import Money
from erp_gateway.models import ClaimLineInput, IdempotencyRecord, LineChange, RmaLineInput
from erp_gateway.protocol import ErpGateway
from fakes.erp_builders import idem_key

B = "B-10421"
SO = "SO-2026-01842"
B4 = "B-40001"
SO_LINES = "SO-2026-02003"
EMAIL = "anna.larsen@nordhavn.example"


def eur(minor: int) -> Money:
    return Money(amount_minor=minor, currency="EUR")


async def _money_state(g: Any) -> dict[str, Any]:
    order = await g.get_order(B, SO)
    invoices = await g.get_invoices(B, SO)
    return {
        "version": order.version,
        "refunded": order.refunded,
        "credit_notes": len([i for i in invoices if i.kind == "credit_note"]),
        "history": len(await g.get_refund_history(B, SO)),
    }


async def _record(g: Any, key: str) -> IdempotencyRecord:
    record = await g.lookup_idempotency(key)
    assert isinstance(record, IdempotencyRecord), f"no ledger row for {key}"
    return record


# --- lookup ------------------------------------------------------------------------------
async def test_lookup_of_an_unknown_key_is_none(gateway: ErpGateway) -> None:
    assert await gateway.lookup_idempotency(idem_key("never-used")) is None


async def test_lookup_returns_what_was_written(gateway: ErpGateway) -> None:
    key = idem_key("lookup")
    version = (await gateway.get_order(B, SO)).version
    res = await gateway.create_credit_note(
        B,
        SO,
        expected_version=version,
        amount=eur(100),
        reason="contract: lookup",
        idempotency_key=key,
    )
    record = await _record(gateway, key)
    assert isinstance(record, IdempotencyRecord)
    assert record.key == key
    assert record.operation == "create_credit_note"
    assert record.res_model
    assert record.res_ids
    assert all(isinstance(i, str) and i for i in record.res_ids)
    assert res.credit_note_id in record.res_ids
    assert re.fullmatch(r"[0-9a-f]{64}", record.payload_hash)
    assert isinstance(record.result, dict)
    assert record.created_at.utcoffset() == timedelta(0)  # tz-aware UTC


async def test_the_ledger_names_the_operation_of_each_write(gateway: ErpGateway) -> None:
    claim_key, contact_key = idem_key("op-claim"), idem_key("op-contact")
    await gateway.create_claim(
        B,
        SO,
        claim_type="damage",
        lines=[ClaimLineInput(sku="P-100", qty_affected=1)],
        description="contract: operation names",
        idempotency_key=claim_key,
    )
    await gateway.update_contact(B, "C-10421-1", phone="+45 5555 0101", idempotency_key=contact_key)
    assert (await _record(gateway, claim_key)).operation == "create_claim"
    assert (await _record(gateway, contact_key)).operation == "update_contact"


# --- duplicates write once and return the original ------------------------------------------
async def test_duplicate_credit_note_returns_the_original_and_writes_once(
    gateway: ErpGateway,
) -> None:
    key = idem_key("cn")
    before = await _money_state(gateway)
    args: dict[str, Any] = {"amount": eur(300), "reason": "contract: duplicate credit note"}
    first = await gateway.create_credit_note(
        B, SO, expected_version=before["version"], idempotency_key=key, **args
    )
    after_first = await _money_state(gateway)
    assert after_first["credit_notes"] == before["credit_notes"] + 1
    assert after_first["refunded"].amount_minor == before["refunded"].amount_minor + 300

    again = await gateway.create_credit_note(
        B, SO, expected_version=before["version"], idempotency_key=key, **args
    )
    assert again.credit_note_id == first.credit_note_id
    assert again.number == first.number
    assert again.order_version == first.order_version  # the version at the first write
    assert again.amount == first.amount
    assert await _money_state(gateway) == after_first  # nothing was written the second time


async def test_duplicate_refund_returns_the_original_and_writes_once(gateway: ErpGateway) -> None:
    key = idem_key("rf")
    version = (await gateway.get_order(B, SO)).version
    args: dict[str, Any] = {"amount": eur(200), "reason": "contract: duplicate refund"}
    first = await gateway.create_refund(
        B, SO, expected_version=version, idempotency_key=key, **args
    )
    after_first = await _money_state(gateway)
    again = await gateway.create_refund(
        B, SO, expected_version=version, idempotency_key=key, **args
    )
    assert again.refund_id == first.refund_id
    assert (again.kind, again.amount) == ("refund", eur(200))
    assert await _money_state(gateway) == after_first


async def test_duplicate_claim_returns_the_original_and_writes_once(gateway: ErpGateway) -> None:
    key = idem_key("claim")
    args: dict[str, Any] = {
        "claim_type": "damage",
        "lines": [ClaimLineInput(sku="P-100", qty_affected=1)],
        "description": "contract: duplicate claim",
    }
    before = len(await gateway.get_claims(B, SO))
    first = await gateway.create_claim(B, SO, idempotency_key=key, **args)
    again = await gateway.create_claim(B, SO, idempotency_key=key, **args)
    claims = await gateway.get_claims(B, SO)
    assert again.claim_id == first.claim_id
    assert len(claims) == before + 1
    assert [c.claim_id for c in claims].count(first.claim_id) == 1


async def test_duplicate_register_document_sent_returns_the_original(gateway: ErpGateway) -> None:
    key = idem_key("doc")
    doc = next(d for d in await gateway.list_documents(B, SO) if d.doc_type == "CI")
    sent_at = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
    args: dict[str, Any] = {"doc_id": doc.doc_id, "to_email": EMAIL, "sent_at": sent_at}
    first = await gateway.register_document_sent(B, SO, idempotency_key=key, **args)
    again = await gateway.register_document_sent(B, SO, idempotency_key=key, **args)
    assert again == first
    assert (again.doc_id, again.sent_to, again.sent_at) == (doc.doc_id, EMAIL, sent_at)
    record = await _record(gateway, key)
    assert record.operation == "register_document_sent"


async def test_duplicate_update_contact_returns_the_original(gateway: ErpGateway) -> None:
    key = idem_key("contact")
    first = await gateway.update_contact(B, "C-10421-1", phone="+45 5555 0199", idempotency_key=key)
    # a later, different edit by someone else; the duplicate must not undo it
    await gateway.update_contact(B, "C-10421-1", phone="+45 5555 0200", idempotency_key=idem_key())
    again = await gateway.update_contact(B, "C-10421-1", phone="+45 5555 0199", idempotency_key=key)
    assert again.phone == first.phone == "+45 5555 0199"
    current = await gateway.find_contact_by_email(EMAIL)
    assert current is not None
    assert current.phone == "+45 5555 0200"  # the duplicate wrote nothing


async def test_duplicate_change_order_lines_returns_the_original_and_writes_once(
    gateway: ErpGateway,
) -> None:
    key = idem_key("lines")
    before = await gateway.get_order(B4, SO_LINES)
    line = before.lines[0]
    args: dict[str, Any] = {"changes": [LineChange(sku=line.sku, new_qty=line.qty + 1)]}
    first = await gateway.change_order_lines(
        B4, SO_LINES, expected_version=before.version, idempotency_key=key, **args
    )
    again = await gateway.change_order_lines(
        B4, SO_LINES, expected_version=before.version, idempotency_key=key, **args
    )
    assert again.version == first.version != before.version
    current = await gateway.get_order(B4, SO_LINES)
    assert current.version == first.version  # not bumped a second time
    assert {ln.sku: ln.qty for ln in current.lines}[line.sku] == line.qty + 1  # not +2


async def test_duplicate_rma_returns_the_original_and_writes_once(gateway: ErpGateway) -> None:
    key = idem_key("rma")
    version = (await gateway.get_order(B, SO)).version
    args: dict[str, Any] = {"lines": [RmaLineInput(sku="P-200", qty=1)], "reason_code": "damaged"}
    first = await gateway.create_rma(B, SO, expected_version=version, idempotency_key=key, **args)
    after_first = (await gateway.get_order(B, SO)).version
    again = await gateway.create_rma(B, SO, expected_version=version, idempotency_key=key, **args)
    assert again.rma_id == first.rma_id
    assert again.order_version == first.order_version
    assert (await gateway.get_order(B, SO)).version == after_first


# --- the same key with a different payload ---------------------------------------------------
async def test_same_key_with_different_args_is_rejected_and_writes_nothing(
    gateway: ErpGateway,
) -> None:
    key = idem_key("reuse")
    version = (await gateway.get_order(B, SO)).version
    first = await gateway.create_credit_note(
        B, SO, expected_version=version, amount=eur(150), reason="r", idempotency_key=key
    )
    after_first = await _money_state(gateway)
    record = await _record(gateway, key)
    for amount, reason in ((eur(151), "r"), (eur(150), "other reason")):
        with pytest.raises(ValidationError, match="idempotency_key_reuse"):
            await gateway.create_credit_note(
                B,
                SO,
                expected_version=first.order_version,
                amount=amount,
                reason=reason,
                idempotency_key=key,
            )
    assert await _money_state(gateway) == after_first
    assert await _record(gateway, key) == record


async def test_the_claim_id_is_part_of_the_payload(gateway: ErpGateway) -> None:
    """M2 gate G1: the same key with another claim (or with / without one) is a reuse."""
    from erp_gateway.models import ClaimLineInput

    claims = [
        await gateway.create_claim(
            B,
            SO,
            claim_type="damage",
            lines=[ClaimLineInput(sku="P-100", qty_affected=1)],
            description="contract: claim for the hash",
            idempotency_key=idem_key("claim"),
        )
        for _ in range(2)
    ]
    key = idem_key("claim-reuse")
    erp: Any = gateway
    version = (await gateway.get_order(B, SO)).version
    first = await erp.create_credit_note(
        B,
        SO,
        expected_version=version,
        amount=eur(150),
        reason="r",
        idempotency_key=key,
        claim_id=claims[0].claim_id,
    )
    after_first = await _money_state(gateway)
    for other in (claims[1].claim_id, None):
        with pytest.raises(ValidationError, match="idempotency_key_reuse"):
            await erp.create_credit_note(
                B,
                SO,
                expected_version=first.order_version,
                amount=eur(150),
                reason="r",
                idempotency_key=key,
                claim_id=other,
            )
    assert await _money_state(gateway) == after_first


async def test_same_key_for_a_different_operation_is_a_reuse(gateway: ErpGateway) -> None:
    key = idem_key("cross-op")
    version = (await gateway.get_order(B, SO)).version
    first = await gateway.create_credit_note(
        B, SO, expected_version=version, amount=eur(120), reason="r", idempotency_key=key
    )
    after_first = await _money_state(gateway)
    with pytest.raises(ValidationError, match="idempotency_key_reuse"):
        await gateway.create_refund(
            B,
            SO,
            expected_version=first.order_version,
            amount=eur(120),
            reason="r",
            idempotency_key=key,
        )
    assert await _money_state(gateway) == after_first


async def test_the_expected_version_is_not_part_of_the_payload(gateway: ErpGateway) -> None:
    """A retry carries the original (now stale) version; it must match, not be a reuse."""
    key = idem_key("ver")
    version = (await gateway.get_order(B, SO)).version
    args: dict[str, Any] = {"amount": eur(110), "reason": "contract: version not hashed"}
    first = await gateway.create_credit_note(
        B, SO, expected_version=version, idempotency_key=key, **args
    )
    again = await gateway.create_credit_note(
        B, SO, expected_version=first.order_version, idempotency_key=key, **args
    )
    assert again.credit_note_id == first.credit_note_id


# --- failed writes leave no ledger row -------------------------------------------------------
async def test_a_write_that_fails_validation_leaves_no_ledger_row(gateway: ErpGateway) -> None:
    order = await gateway.get_order(B, SO)
    too_much = eur(order.paid.amount_minor - order.refunded.amount_minor + 1)
    key = idem_key("over")
    for call in (gateway.create_credit_note, gateway.create_refund):
        with pytest.raises(ValidationError):
            await call(
                B,
                SO,
                expected_version=order.version,
                amount=too_much,
                reason="r",
                idempotency_key=key,
            )
        assert await gateway.lookup_idempotency(key) is None
    key = idem_key("sku")
    with pytest.raises(ValidationError):
        await gateway.create_rma(
            B,
            SO,
            expected_version=order.version,
            lines=[RmaLineInput(sku="P-NOPE", qty=1)],
            reason_code="damaged",
            idempotency_key=key,
        )
    assert await gateway.lookup_idempotency(key) is None
    key = idem_key("claim-sku")
    with pytest.raises(ValidationError):
        await gateway.create_claim(
            B,
            SO,
            claim_type="damage",
            lines=[ClaimLineInput(sku="P-300", qty_affected=1)],  # not on the order
            description="x",
            idempotency_key=key,
        )
    assert await gateway.lookup_idempotency(key) is None


async def test_a_stale_version_leaves_no_ledger_row_and_the_key_stays_usable(
    gateway: ErpGateway,
) -> None:
    key = idem_key("stale")
    version = (await gateway.get_order(B, SO)).version
    with pytest.raises(Conflict):
        await gateway.create_credit_note(
            B,
            SO,
            expected_version="stale-version-token",
            amount=eur(100),
            reason="r",
            idempotency_key=key,
        )
    assert await gateway.lookup_idempotency(key) is None
    res = await gateway.create_credit_note(  # same key, now with the right version
        B, SO, expected_version=version, amount=eur(100), reason="r", idempotency_key=key
    )
    assert res.amount == eur(100)
    assert await gateway.lookup_idempotency(key) is not None


# --- the ledger is append-only in effect ----------------------------------------------------
async def test_the_ledger_row_survives_later_edits_of_the_same_order(gateway: ErpGateway) -> None:
    key = idem_key("survive")
    version = (await gateway.get_order(B, SO)).version
    res = await gateway.create_credit_note(
        B, SO, expected_version=version, amount=eur(130), reason="r", idempotency_key=key
    )
    record = await _record(gateway, key)
    later = await gateway.create_refund(
        B,
        SO,
        expected_version=res.order_version,
        amount=eur(130),
        reason="r",
        idempotency_key=idem_key(),
    )
    await gateway.create_claim(
        B,
        SO,
        claim_type="damage",
        lines=[ClaimLineInput(sku="P-100", qty_affected=1)],
        description="contract: later edit",
        idempotency_key=idem_key(),
    )
    assert later.refund_id != res.credit_note_id
    assert await _record(gateway, key) == record  # unchanged: same hash, result, res_ids, time


async def test_a_later_write_with_another_key_does_not_touch_the_first_record(
    gateway: ErpGateway,
) -> None:
    key_a, key_b = idem_key("a"), idem_key("b")
    version = (await gateway.get_order(B, SO)).version
    a = await gateway.create_credit_note(
        B, SO, expected_version=version, amount=eur(100), reason="r", idempotency_key=key_a
    )
    record_a = await _record(gateway, key_a)
    b = await gateway.create_credit_note(
        B, SO, expected_version=a.order_version, amount=eur(100), reason="r", idempotency_key=key_b
    )
    assert b.credit_note_id != a.credit_note_id  # same args, other key: a new write
    assert await _record(gateway, key_a) == record_a
    record_b = await _record(gateway, key_b)
    assert record_b.payload_hash == record_a.payload_hash  # same args, same hash
    assert record_b.res_ids != record_a.res_ids


# --- ledger before version -----------------------------------------------------------------
async def test_duplicate_after_the_order_version_changed_returns_the_stored_result(
    gateway: ErpGateway,
) -> None:
    key = idem_key("moved")
    v0 = (await gateway.get_order(B, SO)).version
    args: dict[str, Any] = {"amount": eur(140), "reason": "contract: version moved"}
    first = await gateway.create_credit_note(
        B, SO, expected_version=v0, idempotency_key=key, **args
    )
    await gateway.create_credit_note(  # another write moves the version on
        B,
        SO,
        expected_version=first.order_version,
        amount=eur(100),
        reason="r",
        idempotency_key=idem_key(),
    )
    moved = await _money_state(gateway)
    assert moved["version"] != v0
    again = await gateway.create_credit_note(  # retry with the original, stale, version
        B, SO, expected_version=v0, idempotency_key=key, **args
    )
    assert again.credit_note_id == first.credit_note_id
    assert again.order_version == first.order_version
    assert await _money_state(gateway) == moved  # no Conflict, nothing written


# --- cancel_order: destructive on Odoo, so Fake only -----------------------------------------
async def test_fake_duplicate_cancel_returns_the_original_and_cancels_once(
    fake_gateway: Any,
) -> None:
    key = idem_key("cancel")
    so, buyer = "SO-2026-02002", B4
    before = await fake_gateway.get_order(buyer, so)
    first = await fake_gateway.cancel_order(
        buyer, so, expected_version=before.version, reason_code="buyer_request", idempotency_key=key
    )
    again = await fake_gateway.cancel_order(
        buyer, so, expected_version=before.version, reason_code="buyer_request", idempotency_key=key
    )
    assert (first.status, again.status) == ("CANCELLED", "CANCELLED")
    assert again.version == first.version
    assert (await fake_gateway.get_order(buyer, so)).version == first.version
    record = await _record(fake_gateway, key)
    assert record.operation == "cancel_order"
    with pytest.raises(ValidationError, match="idempotency_key_reuse"):
        await fake_gateway.cancel_order(
            buyer, so, expected_version=first.version, reason_code="other", idempotency_key=key
        )


# --- cancel_order fee (M2 gate G7), Fake only (one cancellable order on Odoo) ----------------
async def _cancel(g: Any, buyer: str, so: str, key: str, **kw: Any) -> Any:
    order = await g.get_order(buyer, so)
    await g.cancel_order(
        buyer,
        so,
        expected_version=order.version,
        reason_code="buyer_request",
        idempotency_key=key,
        **kw,
    )
    return order


@pytest.mark.parametrize("fee_kw", [{}, {"fee": Money(amount_minor=0, currency="GBP")}])
async def test_fake_cancel_without_a_fee_books_no_invoice(
    fake_gateway: Any, fee_kw: dict[str, Any]
) -> None:
    key = idem_key("cancel-free")
    before = await fake_gateway.get_invoices(B4, "SO-2026-02002")
    await _cancel(fake_gateway, B4, "SO-2026-02002", key, **fee_kw)
    assert await fake_gateway.get_invoices(B4, "SO-2026-02002") == before  # no zero invoice
    record = await _record(fake_gateway, key)
    assert record.result["fee_invoice_id"] is None
    assert record.result["fee_invoice_number"] is None


async def test_fake_cancel_fee_is_booked_as_an_invoice_and_never_nets_the_deposit(
    fake_gateway: Any,
) -> None:
    key = idem_key("cancel-fee")
    buyer, so = "B-30001", "SO-2026-03001"  # USD order with a paid deposit invoice
    order = await fake_gateway.get_order(buyer, so)
    invoices = {i.invoice_id for i in await fake_gateway.get_invoices(buyer, so)}
    history = len(await fake_gateway.get_refund_history(buyer, so))
    fee = Money(amount_minor=15_000, currency="USD")
    await _cancel(fake_gateway, buyer, so, key, fee=fee)
    after = await fake_gateway.get_order(buyer, so)
    new = [i for i in await fake_gateway.get_invoices(buyer, so) if i.invoice_id not in invoices]
    assert [(i.kind, i.amount) for i in new] == [("invoice", fee)]
    assert after.refunded == order.refunded  # the deposit is not refunded or credited
    assert len(await fake_gateway.get_refund_history(buyer, so)) == history
    assert not [i for i in await fake_gateway.get_invoices(buyer, so) if i.kind == "credit_note"]


async def test_fake_cancel_fee_in_another_currency_is_rejected(fake_gateway: Any) -> None:
    order = await fake_gateway.get_order(B4, "SO-2026-02002")
    with pytest.raises(ValidationError):
        await fake_gateway.cancel_order(
            B4,
            "SO-2026-02002",
            expected_version=order.version,
            reason_code="buyer_request",
            idempotency_key=idem_key(),
            fee=Money(amount_minor=100, currency="EUR"),  # the order is GBP
        )
    assert (await fake_gateway.get_order(B4, "SO-2026-02002")).status != "CANCELLED"
