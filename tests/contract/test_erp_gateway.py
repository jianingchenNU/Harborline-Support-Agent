"""ErpGateway contract suite (M1.6): the same cases run on FakeErpAdapter (CI) and, marked
`odoo`, on OdooAdapter (`make test-odoo`).

Odoo state is shared across tests, so every test is order-independent: it reads the current
version right before writing and asserts relative changes. Destructive tests use dedicated
fixture orders:
  SO-2026-01842 (B-10421, EUR, SHIPPED, paid in full): credit notes, refunds, RMAs
  SO-2026-02002 (B-40001, GBP, IN_PRODUCTION): cancelled by exactly one test
  SO-2026-02003 (B-40001, GBP, IN_PRODUCTION): line changes; stale-version probes
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from common.errors import Conflict, NotFound, Unavailable, ValidationError
from common.money import Money
from erp_gateway.models import ClaimLineInput, LineChange, RmaLineInput
from erp_gateway.protocol import ErpGateway
from fakes.erp_builders import idem_key
from fakes.erp_claims import set_claim_state

B = "B-10421"
SO = "SO-2026-01842"
PO = "NH-4471"
B2 = "B-20001"  # a buyer with no access to B-10421 data
B4 = "B-40001"  # owner of the destructive-test orders
SO_CANCEL = "SO-2026-02002"
SO_LINES = "SO-2026-02003"
B3 = "B-30001"
B5 = "B-50001"  # M6.2a: owner of the one order with an explicit ship-to (no other test uses it)
SO_SHIP = "SO-2026-05001"
SEEDED = ("USD", "EUR", "GBP", "AUD", "JPY", "BHD")


def eur(minor: int) -> Money:
    return Money(amount_minor=minor, currency="EUR")


def _purpose(invoice: Any) -> Any:
    """`InvoiceView.purpose` ("sale" | "cancellation_fee", M2 gate round 2 R2)."""
    return invoice.purpose


def _normalise(message: str, *refs: str) -> str:
    out = message
    for ref in refs:
        out = out.replace(ref, "<ref>")
    return out


async def _state(g: Any, buyer: str, so: str) -> dict[str, Any]:
    order = await g.get_order(buyer, so)
    return {
        "version": order.version,
        "status": order.status,
        "refunded": order.refunded,
        "lines": [(ln.sku, ln.qty) for ln in order.lines],
        "history": len(await g.get_refund_history(buyer, so)),
        "invoices": len(await g.get_invoices(buyer, so)),
    }


# --- reads --------------------------------------------------------------------------------
async def test_get_buyer(gateway: ErpGateway) -> None:
    buyer = await gateway.get_buyer(B)
    assert (buyer.buyer_id, buyer.company, buyer.country, buyer.currency) == (
        B,
        "Nordhavn Interiors ApS",
        "DK",
        "EUR",
    )
    assert buyer.payment_terms == "30/70 T/T"
    assert "credit_hold" not in buyer.account_flags


async def test_buyer_profile_reports_lc_capability(gateway: ErpGateway) -> None:
    capable = await gateway.get_buyer(B)
    assert isinstance(capable.lc_capable, bool)
    assert capable.lc_capable is True  # fixture/seed: B-10421 is L/C capable
    assert capable.payment_terms == "30/70 T/T"  # capability does not change default terms
    for other in (B2, B3, B4):
        profile = await gateway.get_buyer(other)
        assert isinstance(profile.lc_capable, bool)
        assert profile.lc_capable is False


async def test_credit_hold_flag_is_visible(gateway: ErpGateway) -> None:
    assert "credit_hold" in (await gateway.get_buyer(B3)).account_flags


async def test_get_buyer_unknown_is_not_found(gateway: ErpGateway) -> None:
    with pytest.raises(NotFound):
        await gateway.get_buyer("B-NOPE")


async def test_find_contact_by_email_is_trimmed_and_case_insensitive(gateway: ErpGateway) -> None:
    contact = await gateway.find_contact_by_email("  Anna.Larsen@NORDHAVN.example ")
    assert contact is not None
    assert (contact.contact_id, contact.buyer_id, contact.verified) == ("C-10421-1", B, True)
    assert await gateway.find_contact_by_email("nobody@nowhere.example") is None


@pytest.mark.parametrize(
    "address",
    [
        "anna_larsen@nordhavn.example",  # `_` is a single-character wildcard in =ilike
        "anna.larsen@nordhavn_example",
        "%@nordhavn.example",  # `%` matches any run of characters
        "anna.larsen@%",
        "%",
        "_",
        "anna.larsen@nordhavn.exampl_",
        "anna.larsen@nordhavn.example\\",  # literal backslash: no match, no error
        "anna.larsen\\@nordhavn.example",
        "\\%@nordhavn.example",
    ],
)
async def test_find_contact_by_email_never_treats_the_address_as_a_pattern(
    gateway: ErpGateway, address: str
) -> None:
    """Owner item A / FR-ID-01: only an EXACT address (case and outer whitespace aside) finds a
    contact; `%`, `_` and `\\` in the query are literal characters."""
    assert await gateway.find_contact_by_email(address) is None


async def test_find_contact_by_email_returns_the_stored_address(gateway: ErpGateway) -> None:
    contact = await gateway.find_contact_by_email("ANNA.LARSEN@nordhavn.EXAMPLE")
    assert contact is not None
    assert contact.email.strip().lower() == "anna.larsen@nordhavn.example"
    padded = await gateway.find_contact_by_email("\tanna.larsen@nordhavn.example \n")
    assert padded is not None and padded.contact_id == contact.contact_id  # noqa: PT018


async def test_fake_find_contact_with_a_real_underscore_in_the_address(tmp_path: Path) -> None:
    """Fake leg only (the shared Odoo seed has no such contact): an address that really contains
    `_` is found by itself and by nothing that merely fits the wildcard."""
    from fakes.erp_backends import copy_fixture_dir, make_fake  # noqa: F401

    seed = copy_fixture_dir(tmp_path / "erp")
    with (seed / "contacts.jsonl").open("a") as fh:
        fh.write(
            '{"ref": "C-10421-9", "buyer_ref": "B-10421", "name": "Lars Holm",'
            ' "email": "lars_holm@nordhavn.example", "verified": true}\n'
        )
    from erp_gateway.fake import FakeErpAdapter
    from erp_gateway.tracking import FakeLogisticsGateway

    erp = FakeErpAdapter.from_seed_dir(seed, FakeLogisticsGateway.from_seed_dir(seed))
    found = await erp.find_contact_by_email("lars_holm@nordhavn.example")
    assert found is not None and found.contact_id == "C-10421-9"  # noqa: PT018
    assert await erp.find_contact_by_email("lars.holm@nordhavn.example") is None
    assert await erp.find_contact_by_email("larsXholm@nordhavn.example") is None


async def test_get_contact_returns_the_buyers_own_contact(gateway: ErpGateway) -> None:
    contact = await gateway.get_contact(B, "C-10421-1")
    by_email = await gateway.find_contact_by_email("anna.larsen@nordhavn.example")
    assert by_email is not None
    assert contact == by_email  # phone/role may be changed by other tests: compare to the lookup
    assert (contact.contact_id, contact.buyer_id, contact.verified) == ("C-10421-1", B, True)
    assert contact.name
    assert contact.email.lower() == "anna.larsen@nordhavn.example"


async def test_get_contact_of_another_buyer_is_indistinguishable_from_a_missing_one(
    gateway: ErpGateway,
) -> None:
    with pytest.raises(NotFound) as foreign:
        await gateway.get_contact(B2, "C-10421-1")
    with pytest.raises(NotFound) as missing:
        await gateway.get_contact(B2, "C-99999-9")
    assert _normalise(str(foreign.value), "C-10421-1") == _normalise(
        str(missing.value), "C-99999-9"
    )


async def test_get_contact_unknown_id_is_not_found(gateway: ErpGateway) -> None:
    with pytest.raises(NotFound):
        await gateway.get_contact(B, "C-99999-9")


async def test_unverified_contact_is_reported_unverified(gateway: ErpGateway) -> None:
    contact = await gateway.find_contact_by_email("someone@elsewhere.example")
    assert contact is not None
    assert contact.verified is False


async def test_list_verified_contact_emails_is_the_verified_contact_persons_only(
    gateway: ErpGateway,
) -> None:
    """M6.2a: every buyer's verified contact persons, lower case, once each, sorted; the
    unverified contact and company records are not listed (seed: tests/fixtures/erp/contacts)."""
    emails = await gateway.list_verified_contact_emails()
    assert isinstance(emails, list)
    assert all(isinstance(e, str) for e in emails)
    # the Odoo database holds the full seed, so the four verified fixture contacts are a subset
    verified_fixture = {
        "anna.larsen@nordhavn.example",
        "dana@overdue.example",
        "oliver@kensington.example",
        "priya@dockside.example",
    }
    assert verified_fixture <= set(emails)
    assert "someone@elsewhere.example" not in emails  # unverified contact person
    assert len(emails) == len(set(emails))  # no duplicates
    assert emails == sorted(emails)
    assert all(e == e.strip().lower() and "@" in e for e in emails)
    # a sample (first, middle, last, and the fixtures) resolves to a verified contact person
    sample = {emails[0], emails[len(emails) // 2], emails[-1], *verified_fixture}
    for email in sorted(sample):
        contact = await gateway.find_contact_by_email(email)
        assert contact is not None
        assert contact.verified is True


async def test_list_verified_contact_emails_reads_do_not_change_the_data(
    gateway: ErpGateway,
) -> None:
    first = await gateway.list_verified_contact_emails()
    assert await gateway.list_verified_contact_emails() == first
    assert (await gateway.get_order(B, SO)).version == (await gateway.get_order(B, SO)).version


async def test_get_order_by_so_and_by_po_is_the_same_order(gateway: ErpGateway) -> None:
    by_so = await gateway.get_order(B, SO)
    by_po = await gateway.get_order(B, PO)
    assert by_so.so_no == by_po.so_no == SO
    assert by_so.po_no == by_po.po_no == PO
    assert by_so.buyer_id == B
    assert by_so.lines == by_po.lines
    assert by_so.version == by_po.version


async def test_get_order_detail(gateway: ErpGateway) -> None:
    order = await gateway.get_order(B, SO)
    assert order.status == "SHIPPED"
    assert order.currency == "EUR"
    assert order.incoterm == "FOB"
    assert order.payment_terms == "30/70 T/T"
    assert order.total == eur(1_100_000)
    assert order.paid == eur(1_100_000)
    assert order.refunded.currency == "EUR"
    assert order.refunded.amount_minor >= 0
    assert {ln.sku: ln.qty for ln in order.lines} == {"P-100": 100, "P-200": 200}
    assert sum(ln.subtotal.amount_minor for ln in order.lines) == order.total.amount_minor
    assert order.created_at.tzinfo is not None
    assert (order.bl_no, order.pol, order.pod) == ("HLBN26110457", "CNSHA", "DKAAR")


# --- M6.2a: the ship-to data destination screening reads -----------------------------------------
# `OrderDetail.ship_to_country` (ISO code) and `consignee`; no country name on the interface.
async def test_an_explicit_ship_to_is_the_same_on_every_backend(gateway: ErpGateway) -> None:
    order = await gateway.get_order(B5, SO_SHIP)
    assert order.ship_to_country == "DE"
    assert order.consignee == "Hartwell Logistics GmbH"


async def test_the_ship_to_country_is_a_two_letter_upper_case_code(gateway: ErpGateway) -> None:
    order = await gateway.get_order(B5, SO_SHIP)
    assert order.ship_to_country is not None
    assert re.fullmatch(r"[A-Z]{2}", order.ship_to_country)


async def test_the_fake_answers_none_for_an_order_without_a_ship_to(
    fake_gateway: ErpGateway,
) -> None:
    """FAKE ONLY: an order whose seed row has no `ship_to_country` / `consignee` gives None, never
    a guess. Real Odoo is not pinned here: `partner_shipping_id` defaults to the buyer's own
    partner, so it returns the buyer's address for such an order."""
    order = await fake_gateway.get_order(B, SO)
    assert order.ship_to_country is None
    assert order.consignee is None


async def test_list_orders_is_scoped_and_newest_first(gateway: ErpGateway) -> None:
    orders = await gateway.list_orders(B)
    so_nos = [o.so_no for o in orders]
    assert SO in so_nos
    assert "SO-2026-01500" in so_nos
    assert not any(n in so_nos for n in ("SO-2026-02001", "SO-2026-03001"))
    created = [o.created_at for o in orders]
    assert created == sorted(created, reverse=True)
    assert all(o.total.currency == "EUR" for o in orders)


async def test_list_orders_filters_and_limits(gateway: ErpGateway) -> None:
    cancelled = await gateway.list_orders(B, status="CANCELLED")
    assert [o.so_no for o in cancelled] == ["SO-2026-01500"]
    assert len(await gateway.list_orders(B, limit=1)) == 1
    for bad in (0, 21):
        with pytest.raises(ValidationError):
            await gateway.list_orders(B, limit=bad)


async def test_get_invoices(gateway: ErpGateway) -> None:
    invoices = [i for i in await gateway.get_invoices(B, SO) if i.kind == "invoice"]
    assert len(invoices) == 2
    assert sum(i.amount.amount_minor for i in invoices) == 1_100_000
    assert all(i.amount.currency == "EUR" for i in invoices)
    assert all(i.payment_state in ("paid", "in_payment") for i in invoices)
    assert all(i.residual.amount_minor == 0 for i in invoices)
    assert len({i.invoice_id for i in invoices}) == 2


async def test_list_documents(gateway: ErpGateway) -> None:
    docs = await gateway.list_documents(B, SO)
    ci = [d for d in docs if d.doc_type == "CI"]
    assert [d.number for d in ci] == ["CI-2026-01842"]
    assert ci[0].issued_at is not None


async def test_get_product_and_search(gateway: ErpGateway) -> None:
    product = await gateway.get_product("P-100")
    assert product.description == "Oak side table"
    assert (product.hs_code, product.moq, product.carton_qty) == ("940360", 50, 4)
    assert product.certifications == ["FSC"]
    assert product.list_price == Money(amount_minor=5400, currency="USD")
    with pytest.raises(NotFound):
        await gateway.get_product("P-NOPE")
    found = await gateway.search_products("OAK")
    assert "P-100" in [p.sku for p in found]
    assert [p.sku for p in await gateway.search_products("p-200")] == ["P-200"]
    assert len(await gateway.search_products("P-", limit=2)) <= 2
    for bad in (0, 11):
        with pytest.raises(ValidationError):
            await gateway.search_products("P-", limit=bad)


async def test_claims_and_refund_history_are_lists(gateway: ErpGateway) -> None:
    claims = await gateway.get_claims(B, SO)
    history = await gateway.get_refund_history(B, SO)
    assert isinstance(claims, list)
    assert isinstance(history, list)
    assert all(h.amount.amount_minor > 0 for h in history)


async def test_get_fx_rate_is_consistent(gateway: ErpGateway) -> None:
    for a in SEEDED:
        for b in SEEDED:
            fwd = await gateway.get_fx_rate(a, b)
            back = await gateway.get_fx_rate(b, a)
            assert (fwd.from_currency, fwd.to_currency) == (a, b)
            assert isinstance(fwd.as_of, date)
            assert abs(fwd.rate * back.rate - Decimal(1)) < Decimal("1e-9"), (a, b)
    assert (await gateway.get_fx_rate("USD", "USD")).rate == 1
    assert (await gateway.get_fx_rate("USD", "EUR")).rate > 0


# --- scoping: no existence leaks ------------------------------------------------------------
async def test_foreign_order_is_indistinguishable_from_a_missing_one(gateway: ErpGateway) -> None:
    for foreign, missing in ((SO, "SO-2026-09999"), (PO, "ZZ-0000")):
        with pytest.raises(NotFound) as real:
            await gateway.get_order(B2, foreign)
        with pytest.raises(NotFound) as none:
            await gateway.get_order(B2, missing)
        assert _normalise(str(real.value), foreign) == _normalise(str(none.value), missing)


ScopedRead = Callable[[ErpGateway, str, str], Awaitable[Any]]


async def _invoices(g: ErpGateway, b: str, so: str) -> Any:
    return await g.get_invoices(b, so)


async def _documents(g: ErpGateway, b: str, so: str) -> Any:
    return await g.list_documents(b, so)


async def _claims(g: ErpGateway, b: str, so: str) -> Any:
    return await g.get_claims(b, so)


async def _history(g: ErpGateway, b: str, so: str) -> Any:
    return await g.get_refund_history(b, so)


@pytest.mark.parametrize(
    "read",
    [_invoices, _documents, _claims, _history],
    ids=["invoices", "docs", "claims", "refunds"],
)
async def test_foreign_order_children_raise_the_same_not_found(
    gateway: ErpGateway, read: ScopedRead
) -> None:
    with pytest.raises(NotFound) as real:
        await read(gateway, B2, SO)
    with pytest.raises(NotFound) as none:
        await read(gateway, B2, "SO-2026-09999")
    assert _normalise(str(real.value), SO) == _normalise(str(none.value), "SO-2026-09999")


async def test_foreign_contact_is_indistinguishable_from_a_missing_one(
    gateway: ErpGateway,
) -> None:
    with pytest.raises(NotFound) as real:
        await gateway.update_contact(B2, "C-10421-1", phone="+45 1", idempotency_key=idem_key())
    with pytest.raises(NotFound) as none:
        await gateway.update_contact(B2, "C-99999-9", phone="+45 1", idempotency_key=idem_key())
    assert _normalise(str(real.value), "C-10421-1") == _normalise(str(none.value), "C-99999-9")
    contact = await gateway.find_contact_by_email("anna.larsen@nordhavn.example")
    assert contact is not None
    assert contact.phone != "+45 1"


async def test_foreign_writes_are_refused_and_write_nothing(gateway: ErpGateway) -> None:
    before = await _state(gateway, B, SO)
    version = before["version"]
    with pytest.raises(NotFound):
        await gateway.create_credit_note(
            B2,
            SO,
            expected_version=version,
            amount=eur(100),
            reason="x",
            idempotency_key=idem_key(),
        )
    with pytest.raises(NotFound):
        await gateway.cancel_order(
            B2, SO, expected_version=version, reason_code="x", idempotency_key=idem_key()
        )
    with pytest.raises(NotFound):
        await gateway.create_claim(
            B2,
            SO,
            claim_type="damage",
            lines=[ClaimLineInput(sku="P-100", qty_affected=1)],
            description="x",
            idempotency_key=idem_key(),
        )
    assert await _state(gateway, B, SO) == before


# --- versions -----------------------------------------------------------------------------
async def test_version_is_non_empty_and_stable_across_reads(gateway: ErpGateway) -> None:
    first = await gateway.get_order(B, SO)
    second = await gateway.get_order(B, SO)
    assert isinstance(first.version, str)
    assert first.version
    assert first.version == second.version


async def test_credit_note_changes_version_and_is_booked(gateway: ErpGateway) -> None:
    before = await gateway.get_order(B, SO)
    result = await gateway.create_credit_note(
        B,
        SO,
        expected_version=before.version,
        amount=eur(115_000),
        reason="contract: damage",
        idempotency_key=idem_key(),
    )
    after = await gateway.get_order(B, SO)
    assert result.amount == eur(115_000)
    assert result.order_version == after.version != before.version
    assert after.refunded.amount_minor == before.refunded.amount_minor + 115_000
    credit_notes = [i for i in await gateway.get_invoices(B, SO) if i.kind == "credit_note"]
    assert any(c.number == result.number for c in credit_notes)
    assert any(c.amount == eur(115_000) for c in credit_notes)
    history = await gateway.get_refund_history(B, SO)
    assert any(h.kind == "credit_note" and h.amount == eur(115_000) for h in history)


async def test_refund_changes_version_and_is_booked(gateway: ErpGateway) -> None:
    before = await gateway.get_order(B, SO)
    refund = await gateway.create_refund(
        B,
        SO,
        expected_version=before.version,
        amount=eur(2_500),
        reason="contract: refund",
        idempotency_key=idem_key(),
    )
    after = await gateway.get_order(B, SO)
    assert refund.kind == "refund"
    assert refund.amount == eur(2_500)
    assert after.version != before.version
    assert after.refunded.amount_minor == before.refunded.amount_minor + 2_500
    history = await gateway.get_refund_history(B, SO)
    assert any(h.refund_id == refund.refund_id for h in history)


async def test_change_order_lines_changes_version_and_quantity(gateway: ErpGateway) -> None:
    before = await gateway.get_order(B4, SO_LINES)
    line = before.lines[0]
    after = await gateway.change_order_lines(
        B4,
        SO_LINES,
        expected_version=before.version,
        changes=[LineChange(sku=line.sku, new_qty=line.qty + 1)],
        idempotency_key=idem_key(),
    )
    assert after.version != before.version
    reread = await gateway.get_order(B4, SO_LINES)
    assert reread.version == after.version
    assert {ln.sku: ln.qty for ln in reread.lines}[line.sku] == line.qty + 1
    assert reread.total.amount_minor == before.total.amount_minor + line.unit_price.amount_minor


async def test_cancel_changes_version_and_status(gateway: ErpGateway) -> None:
    before = await gateway.get_order(B4, SO_CANCEL)
    assert before.status != "CANCELLED"
    invoices_before = {i.invoice_id for i in await gateway.get_invoices(B4, SO_CANCEL)}
    history_before = len(await gateway.get_refund_history(B4, SO_CANCEL))
    fee = Money(amount_minor=15_000, currency="GBP")
    key = idem_key()
    erp: Any = gateway  # `fee` is the M2 gate G7 parameter
    after = await erp.cancel_order(
        B4,
        SO_CANCEL,
        expected_version=before.version,
        reason_code="buyer_request",
        idempotency_key=key,
        fee=fee,
    )
    assert after.status == "CANCELLED"
    assert after.version != before.version
    assert (await gateway.get_order(B4, SO_CANCEL)).status == "CANCELLED"
    assert any(o.so_no == SO_CANCEL for o in await gateway.list_orders(B4, status="CANCELLED"))
    # M2 gate G7: the fee is booked as ONE customer invoice linked to the order, in the same
    # write; nothing is refunded or credited (a paid deposit is settled by a separate approval)
    new = [
        i for i in await gateway.get_invoices(B4, SO_CANCEL) if i.invoice_id not in invoices_before
    ]
    assert [(i.kind, i.amount) for i in new] == [("invoice", fee)]
    # M2 gate round 2 (R2): the gateway names the fee invoice; the order's own invoices are "sale"
    assert [_purpose(i) for i in new] == ["cancellation_fee"]
    assert {
        _purpose(i)
        for i in await gateway.get_invoices(B4, SO_CANCEL)
        if i.invoice_id in invoices_before
    } <= {"sale"}
    assert len(await gateway.get_refund_history(B4, SO_CANCEL)) == history_before
    record = await gateway.lookup_idempotency(key)
    assert record is not None
    assert record.operation == "cancel_order"
    assert record.result["fee_invoice_id"] == new[0].invoice_id
    assert record.result["fee_invoice_number"] == new[0].number
    # the fee is part of the payload hash: the same key with another fee is a reuse
    with pytest.raises(ValidationError, match="idempotency_key_reuse"):
        await erp.cancel_order(
            B4,
            SO_CANCEL,
            expected_version=before.version,
            reason_code="buyer_request",
            idempotency_key=key,
            fee=Money(amount_minor=1, currency="GBP"),
        )
    again = await erp.cancel_order(  # the replay returns the original, books nothing more
        B4,
        SO_CANCEL,
        expected_version=before.version,
        reason_code="buyer_request",
        idempotency_key=key,
        fee=fee,
    )
    assert again.status == "CANCELLED"
    assert len(await gateway.get_invoices(B4, SO_CANCEL)) == len(new) + len(invoices_before)


async def test_rma_changes_version(gateway: ErpGateway) -> None:
    before = await gateway.get_order(B, SO)
    rma = await gateway.create_rma(
        B,
        SO,
        expected_version=before.version,
        lines=[RmaLineInput(sku="P-100", qty=1)],
        reason_code="damaged",
        idempotency_key=idem_key(),
    )
    after = await gateway.get_order(B, SO)
    assert rma.so_no == SO
    assert rma.order_version == after.version != before.version
    assert [(ln.sku, ln.qty) for ln in rma.lines] == [("P-100", 1)]


async def test_two_back_to_back_writes_give_three_distinct_versions(gateway: ErpGateway) -> None:
    v0 = (await gateway.get_order(B, SO)).version
    first = await gateway.create_credit_note(
        B,
        SO,
        expected_version=v0,
        amount=eur(100),
        reason="contract: burst 1",
        idempotency_key=idem_key(),
    )
    v1 = first.order_version
    assert v1 == (await gateway.get_order(B, SO)).version
    second = await gateway.create_credit_note(
        B,
        SO,
        expected_version=v1,
        amount=eur(100),
        reason="contract: burst 2",
        idempotency_key=idem_key(),
    )
    v2 = second.order_version
    assert v2 == (await gateway.get_order(B, SO)).version
    assert len({v0, v1, v2}) == 3


async def test_write_with_the_previous_version_conflicts_after_a_write(
    gateway: ErpGateway,
) -> None:
    v0 = (await gateway.get_order(B, SO)).version
    await gateway.create_refund(
        B, SO, expected_version=v0, amount=eur(100), reason="contract", idempotency_key=idem_key()
    )
    with pytest.raises(Conflict) as exc:
        await gateway.create_refund(
            B,
            SO,
            expected_version=v0,
            amount=eur(100),
            reason="contract",
            idempotency_key=idem_key(),
        )
    assert exc.value.details["current_version"] == (await gateway.get_order(B, SO)).version


# --- stale versions: Conflict, nothing written ---------------------------------------------
Write = Callable[[ErpGateway, str, str, str], Awaitable[Any]]


async def _w_lines(g: ErpGateway, b: str, so: str, v: str) -> Any:
    return await g.change_order_lines(
        b,
        so,
        expected_version=v,
        changes=[LineChange(sku="P-100", new_qty=1)],
        idempotency_key=idem_key(),
    )


async def _w_cancel(g: ErpGateway, b: str, so: str, v: str) -> Any:
    return await g.cancel_order(
        b, so, expected_version=v, reason_code="buyer_request", idempotency_key=idem_key()
    )


async def _w_credit(g: ErpGateway, b: str, so: str, v: str) -> Any:
    return await g.create_credit_note(
        b, so, expected_version=v, amount=eur(100), reason="r", idempotency_key=idem_key()
    )


async def _w_refund(g: ErpGateway, b: str, so: str, v: str) -> Any:
    return await g.create_refund(
        b, so, expected_version=v, amount=eur(100), reason="r", idempotency_key=idem_key()
    )


async def _w_rma(g: ErpGateway, b: str, so: str, v: str) -> Any:
    return await g.create_rma(
        b,
        so,
        expected_version=v,
        lines=[RmaLineInput(sku="P-100", qty=1)],
        reason_code="damaged",
        idempotency_key=idem_key(),
    )


STALE: list[tuple[Write, str, str]] = [
    (_w_lines, B4, SO_LINES),
    (_w_cancel, B4, SO_LINES),
    (_w_credit, B, SO),
    (_w_refund, B, SO),
    (_w_rma, B, SO),
]


@pytest.mark.parametrize(
    ("write", "buyer", "so"),
    STALE,
    ids=["change_order_lines", "cancel_order", "credit_note", "refund", "rma"],
)
async def test_stale_version_conflicts_and_nothing_is_written(
    gateway: ErpGateway, write: Write, buyer: str, so: str
) -> None:
    before = await _state(gateway, buyer, so)
    with pytest.raises(Conflict) as exc:
        await write(gateway, buyer, so, "stale-version-token")
    assert exc.value.details["current_version"] == before["version"]
    assert await _state(gateway, buyer, so) == before


# --- validation errors write nothing -------------------------------------------------------
async def test_currency_mismatch_is_rejected(gateway: ErpGateway) -> None:
    before = await _state(gateway, B, SO)
    usd = Money(amount_minor=100, currency="USD")
    for call in (gateway.create_credit_note, gateway.create_refund):
        with pytest.raises(ValidationError):
            await call(
                B,
                SO,
                expected_version=before["version"],
                amount=usd,
                reason="r",
                idempotency_key=idem_key(),
            )
    assert await _state(gateway, B, SO) == before


async def test_over_refund_is_rejected(gateway: ErpGateway) -> None:
    order = await gateway.get_order(B, SO)
    before = await _state(gateway, B, SO)
    too_much = eur(order.paid.amount_minor - order.refunded.amount_minor + 1)
    for call in (gateway.create_credit_note, gateway.create_refund):
        with pytest.raises(ValidationError):
            await call(
                B,
                SO,
                expected_version=order.version,
                amount=too_much,
                reason="r",
                idempotency_key=idem_key(),
            )
    assert await _state(gateway, B, SO) == before


async def test_non_positive_amount_is_rejected(gateway: ErpGateway) -> None:
    before = await _state(gateway, B, SO)
    for minor in (0, -100):
        with pytest.raises(ValidationError):
            await gateway.create_credit_note(
                B,
                SO,
                expected_version=before["version"],
                amount=eur(minor),
                reason="r",
                idempotency_key=idem_key(),
            )
    assert await _state(gateway, B, SO) == before


async def test_unknown_sku_is_rejected(gateway: ErpGateway) -> None:
    before = await _state(gateway, B4, SO_LINES)
    with pytest.raises(ValidationError):
        await gateway.change_order_lines(
            B4,
            SO_LINES,
            expected_version=before["version"],
            changes=[LineChange(sku="P-NOPE", new_qty=1)],
            idempotency_key=idem_key(),
        )
    shipped = await _state(gateway, B, SO)
    with pytest.raises(ValidationError):
        await gateway.create_rma(
            B,
            SO,
            expected_version=shipped["version"],
            lines=[RmaLineInput(sku="P-NOPE", qty=1)],
            reason_code="damaged",
            idempotency_key=idem_key(),
        )
    assert await _state(gateway, B4, SO_LINES) == before
    assert await _state(gateway, B, SO) == shipped


async def test_cancel_after_shipment_is_rejected(gateway: ErpGateway) -> None:
    before = await _state(gateway, B, SO)
    with pytest.raises(ValidationError):
        await gateway.cancel_order(
            B,
            SO,
            expected_version=before["version"],
            reason_code="buyer_request",
            idempotency_key=idem_key(),
        )
    assert await _state(gateway, B, SO) == before
    assert before["status"] == "SHIPPED"


async def test_line_change_after_shipment_or_cancellation_is_rejected(
    gateway: ErpGateway,
) -> None:
    for so in (SO, "SO-2026-01500"):
        before = await _state(gateway, B, so)
        sku = before["lines"][0][0]
        with pytest.raises(ValidationError):
            await gateway.change_order_lines(
                B,
                so,
                expected_version=before["version"],
                changes=[LineChange(sku=sku, new_qty=1)],
                idempotency_key=idem_key(),
            )
        assert await _state(gateway, B, so) == before


# --- other writes ---------------------------------------------------------------------------
async def test_create_claim(gateway: ErpGateway) -> None:
    before = await _state(gateway, B, SO)
    claim = await gateway.create_claim(
        B,
        SO,
        claim_type="damage",
        lines=[ClaimLineInput(sku="P-100", qty_affected=2)],
        description="contract: two tables arrived cracked",
        idempotency_key=idem_key(),
    )
    assert claim.so_no == SO
    assert claim.claim_type == "damage"
    assert claim.claim_id
    assert claim.amount.currency == "EUR"
    assert any(c.claim_id == claim.claim_id for c in await gateway.get_claims(B, SO))
    assert (await _state(gateway, B, SO))["lines"] == before["lines"]
    with pytest.raises(ValidationError):
        await gateway.create_claim(
            B,
            SO,
            claim_type="damage",
            lines=[ClaimLineInput(sku="P-300", qty_affected=1)],  # not on the order
            description="x",
            idempotency_key=idem_key(),
        )


async def test_register_document_sent(gateway: ErpGateway) -> None:
    from datetime import UTC, datetime

    doc = next(d for d in await gateway.list_documents(B, SO) if d.doc_type == "CI")
    sent_at = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
    view = await gateway.register_document_sent(
        B,
        SO,
        doc_id=doc.doc_id,
        to_email="anna.larsen@nordhavn.example",
        sent_at=sent_at,
        idempotency_key=idem_key(),
    )
    assert (view.doc_id, view.sent_to, view.sent_at) == (
        doc.doc_id,
        "anna.larsen@nordhavn.example",
        sent_at,
    )
    with pytest.raises(ValidationError):  # not a verified contact of the buyer
        await gateway.register_document_sent(
            B,
            SO,
            doc_id=doc.doc_id,
            to_email="someone@elsewhere.example",
            sent_at=sent_at,
            idempotency_key=idem_key(),
        )


async def test_update_contact_changes_only_given_fields(gateway: ErpGateway) -> None:
    updated = await gateway.update_contact(
        B, "C-10421-1", phone="+45 5555 0101", role="Buyer", idempotency_key=idem_key()
    )
    assert (updated.phone, updated.role) == ("+45 5555 0101", "Buyer")
    assert updated.email == "anna.larsen@nordhavn.example"
    assert updated.name == "Anna Larsen"
    again = await gateway.find_contact_by_email("anna.larsen@nordhavn.example")
    assert again is not None
    assert again.phone == "+45 5555 0101"
    with pytest.raises(ValidationError):
        await gateway.update_contact(B, "C-10421-1", idempotency_key=idem_key())


# --- unavailable --------------------------------------------------------------------------
async def test_fake_timeout_raises_unavailable(fake_gateway: Any) -> None:
    fake_gateway.fail_next(Unavailable("ERP did not respond within 10 seconds"))
    with pytest.raises(Unavailable):
        await fake_gateway.get_order(B, SO)
    assert (await fake_gateway.get_order(B, SO)).so_no == SO  # the failure was one-shot


@pytest.mark.odoo
async def test_odoo_timeout_raises_unavailable(tmp_path: Path) -> None:
    from erp_gateway.json2 import Json2Client
    from erp_gateway.odoo import OdooAdapter
    from erp_gateway.tracking import FakeLogisticsGateway

    client = Json2Client("http://10.255.255.1:9", "odoo", SecretStr("unused"), timeout=0.5)
    try:
        adapter = OdooAdapter(client, FakeLogisticsGateway())
        with pytest.raises(Unavailable):
            await adapter.get_order(B, SO)
    finally:
        await client.aclose()


# --- claim quantity cap (M2 gate G2) ----------------------------------------------------------
async def _open_claim_qty(g: ErpGateway, sku: str) -> int:
    """Quantity of `sku` on every claim of SO that is not rejected (R1: resolved ones count)."""
    return sum(
        ln.qty_affected
        for c in await g.get_claims(B, SO)
        if c.status != "rejected"
        for ln in c.lines
        if ln.sku == sku
    )


async def _claim(g: ErpGateway, sku: str, qty: int, *, so: str = SO, buyer: str = B) -> Any:
    return await g.create_claim(
        buyer,
        so,
        claim_type="damage",
        lines=[ClaimLineInput(sku=sku, qty_affected=qty)],
        description="contract: claim",
        idempotency_key=idem_key(),
    )


async def test_claim_quantity_above_the_ordered_quantity_is_refused(gateway: ErpGateway) -> None:
    before = await _state(gateway, B, SO)
    claims_before = len(await gateway.get_claims(B, SO))
    with pytest.raises(ValidationError, match="claim quantity exceeds the ordered quantity"):
        await _claim(gateway, "P-100", 1_000_000)  # the order has 100
    assert len(await gateway.get_claims(B, SO)) == claims_before
    assert await _state(gateway, B, SO) == before


async def test_claim_quantities_are_cumulative_over_open_claims(gateway: ErpGateway) -> None:
    # P-200 (200 ordered) is only ever claimed by this test: it uses it up. Needs a freshly
    # reset Odoo (make test-odoo resets); the precondition says so.
    ordered = 200
    remaining = ordered - await _open_claim_qty(gateway, "P-200")
    assert remaining >= 2, "P-200 is already (nearly) fully claimed; reset the ERP"
    first = await _claim(gateway, "P-200", remaining - 1)
    assert first.claim_id
    with pytest.raises(ValidationError, match="claim quantity exceeds the ordered quantity"):
        await _claim(gateway, "P-200", 2)  # only 1 left
    assert (await _claim(gateway, "P-200", 1)).claim_id  # exactly the rest
    with pytest.raises(ValidationError, match="claim quantity exceeds the ordered quantity"):
        await _claim(gateway, "P-200", 1)
    assert await _open_claim_qty(gateway, "P-200") == ordered


async def test_claim_quantity_cap_is_per_line(gateway: ErpGateway) -> None:
    # exhausting one SKU never blocks another
    assert (await _claim(gateway, "P-100", 1)).claim_id


# --- claim payout cap (M2 gate G1) -------------------------------------------------------------
# A claim of 2 x P-100 (EUR 50.00 each on the order) is worth EUR 100.00 = 10_000 minor units;
# credits and refunds booked with its claim_id may never add up to more than that.
CLAIM_VALUE = 10_000


async def _claim_of_100(g: Any) -> str:
    return str((await _claim(g, "P-100", 2)).claim_id)


async def _credited(g: Any, claim_id: str, *, buyer: str = B, so: str = SO) -> Money:
    (claim,) = [c for c in await g.get_claims(buyer, so) if c.claim_id == claim_id]
    return claim.credited


async def _credit(g: Any, minor: int, claim_id: str | None) -> Any:
    return await g.create_credit_note(
        B,
        SO,
        expected_version=(await g.get_order(B, SO)).version,
        amount=eur(minor),
        reason="contract: claim credit",
        idempotency_key=idem_key(),
        claim_id=claim_id,
    )


async def _refund(g: Any, minor: int, claim_id: str | None) -> Any:
    return await g.create_refund(
        B,
        SO,
        expected_version=(await g.get_order(B, SO)).version,
        amount=eur(minor),
        reason="contract: claim refund",
        idempotency_key=idem_key(),
        claim_id=claim_id,
    )


async def test_a_new_claim_has_nothing_credited(gateway: ErpGateway) -> None:
    claim = await _claim(gateway, "P-100", 2)
    assert claim.credited == eur(0)
    assert (await _credited(gateway, claim.claim_id)) == eur(0)


async def test_credits_on_a_claim_draw_down_its_value(gateway: ErpGateway) -> None:
    claim_id = await _claim_of_100(gateway)
    await _credit(gateway, 6_000, claim_id)
    assert await _credited(gateway, claim_id) == eur(6_000)
    before = await _state(gateway, B, SO)
    with pytest.raises(ValidationError, match="claim payout exceeds claim value"):
        await _credit(gateway, 4_001, claim_id)  # 6_000 + 4_001 > 10_000
    assert await _state(gateway, B, SO) == before  # nothing written
    assert await _credited(gateway, claim_id) == eur(6_000)
    await _credit(gateway, 4_000, claim_id)  # exactly the rest
    assert await _credited(gateway, claim_id) == eur(CLAIM_VALUE)
    with pytest.raises(ValidationError, match="claim payout exceeds claim value"):
        await _credit(gateway, 1, claim_id)
    assert await _credited(gateway, claim_id) == eur(CLAIM_VALUE)


async def test_one_credit_above_the_claim_value_is_refused(gateway: ErpGateway) -> None:
    claim_id = await _claim_of_100(gateway)
    before = await _state(gateway, B, SO)
    for call in (_credit, _refund):
        with pytest.raises(ValidationError, match="claim payout exceeds claim value"):
            await call(gateway, CLAIM_VALUE + 1, claim_id)
    assert await _state(gateway, B, SO) == before
    assert await _credited(gateway, claim_id) == eur(0)


async def test_credit_and_refund_share_one_claim_budget(gateway: ErpGateway) -> None:
    claim_id = await _claim_of_100(gateway)
    await _credit(gateway, 3_000, claim_id)
    await _refund(gateway, 3_000, claim_id)
    assert await _credited(gateway, claim_id) == eur(6_000)
    for call in (_credit, _refund):
        with pytest.raises(ValidationError, match="claim payout exceeds claim value"):
            await call(gateway, 4_001, claim_id)
    await _refund(gateway, 4_000, claim_id)
    assert await _credited(gateway, claim_id) == eur(CLAIM_VALUE)


async def test_claims_are_independent_budgets(gateway: ErpGateway) -> None:
    first, second = await _claim_of_100(gateway), await _claim_of_100(gateway)
    await _credit(gateway, CLAIM_VALUE, first)
    await _credit(gateway, CLAIM_VALUE, second)  # the first one being used up does not matter
    assert await _credited(gateway, first) == await _credited(gateway, second) == eur(CLAIM_VALUE)


async def test_a_replayed_credit_does_not_draw_down_twice(gateway: ErpGateway) -> None:
    claim_id = await _claim_of_100(gateway)
    key = idem_key()
    version = (await gateway.get_order(B, SO)).version
    args: dict[str, Any] = {
        "expected_version": version,
        "amount": eur(6_000),
        "reason": "contract: replay",
        "idempotency_key": key,
        "claim_id": claim_id,
    }
    first = await gateway.create_credit_note(B, SO, **args)
    again = await gateway.create_credit_note(B, SO, **args)  # same key + payload: stored result
    assert again == first
    assert await _credited(gateway, claim_id) == eur(6_000)


async def test_credit_without_a_claim_still_works_and_draws_nothing(gateway: ErpGateway) -> None:
    claim_id = await _claim_of_100(gateway)
    await _credit(gateway, 100, None)  # the claim_id parameter is optional
    assert await _credited(gateway, claim_id) == eur(0)


async def test_a_claim_of_another_order_cannot_be_credited(gateway: ErpGateway) -> None:
    foreign = await _claim(gateway, "P-100", 1, so=SO_LINES, buyer=B4)  # B-40001's order
    before = await _state(gateway, B, SO)
    for claim_id in (foreign.claim_id, "CLM-DOES-NOT-EXIST"):
        for call in (_credit, _refund):
            with pytest.raises((ValidationError, NotFound)):
                await call(gateway, 100, claim_id)
    assert await _state(gateway, B, SO) == before
    assert await _credited(gateway, foreign.claim_id, buyer=B4, so=SO_LINES) == Money(
        amount_minor=0, currency="GBP"
    )


# --- RMA quantities are capped by the delivered quantity (M2 gate) -----------------------------
async def _rma(g: Any, sku: str, qty: int) -> Any:
    return await g.create_rma(
        B,
        SO,
        expected_version=(await g.get_order(B, SO)).version,
        lines=[RmaLineInput(sku=sku, qty=qty)],
        reason_code="damaged",
        idempotency_key=idem_key(),
    )


async def test_rma_above_the_delivered_quantity_is_refused(gateway: ErpGateway) -> None:
    before = await _state(gateway, B, SO)
    with pytest.raises(ValidationError):
        await _rma(gateway, "P-100", 1_000_000)  # 100 were delivered
    assert await _state(gateway, B, SO) == before


async def test_rma_quantities_add_up_over_earlier_returns(gateway: ErpGateway) -> None:
    # 100 x P-100 delivered; the earlier tests returned a handful at most
    await _rma(gateway, "P-100", 60)
    before = await _state(gateway, B, SO)
    with pytest.raises(ValidationError):
        await _rma(gateway, "P-100", 60)  # 60 + 60 > 100 whatever else was returned
    assert await _state(gateway, B, SO) == before


# --- invoice purpose (M2 gate round 2, R2) -----------------------------------------------------
async def test_invoices_of_an_order_without_a_cancellation_are_sale_invoices(
    gateway: ErpGateway,
) -> None:
    invoices = await gateway.get_invoices(B, SO)
    assert invoices
    assert {_purpose(i) for i in invoices} == {"sale"}  # credit notes included


# --- a claim's state counts (M2 gate round 2, R1) ------------------------------------------------
async def test_resolved_claims_still_count_toward_the_quantity_cap(gateway: ErpGateway) -> None:
    # P-100: 100 ordered. Leave 1 unit free, resolve the claim: the units stay taken.
    remaining = 100 - await _open_claim_qty(gateway, "P-100")
    assert remaining >= 4, "P-100 is nearly fully claimed; reset the ERP"
    big = await _claim(gateway, "P-100", remaining - 1)
    try:  # never leave the units taken, whatever the outcome (shared Odoo state)
        await set_claim_state(gateway, SO, big.claim_id, "resolved")
        with pytest.raises(ValidationError, match="claim quantity exceeds the ordered quantity"):
            await _claim(gateway, "P-100", 2)  # only 1 left although `big` is resolved
    finally:
        await set_claim_state(gateway, SO, big.claim_id, "rejected")  # frees its units
    assert (await _claim(gateway, "P-100", 2)).claim_id  # they are free again


async def test_a_claim_paid_out_and_resolved_cannot_be_claimed_again(gateway: ErpGateway) -> None:
    remaining = 100 - await _open_claim_qty(gateway, "P-100")
    assert remaining >= 4, "P-100 is nearly fully claimed; reset the ERP"
    claim = await _claim(gateway, "P-100", remaining)  # every unit left
    try:
        await _credit(gateway, 100, claim.claim_id)
        await set_claim_state(gateway, SO, claim.claim_id, "resolved")
        before = await _state(gateway, B, SO)
        with pytest.raises(ValidationError, match="claim quantity exceeds the ordered quantity"):
            await _claim(gateway, "P-100", 1)
        assert await _state(gateway, B, SO) == before
    finally:
        await set_claim_state(gateway, SO, claim.claim_id, "rejected")  # give the units back


async def test_payouts_on_a_rejected_claim_are_refused(gateway: ErpGateway) -> None:
    claim_id = await _claim_of_100(gateway)
    await set_claim_state(gateway, SO, claim_id, "rejected")
    before = await _state(gateway, B, SO)
    for call in (_credit, _refund):
        with pytest.raises(ValidationError, match="claim is rejected"):
            await call(gateway, 100, claim_id)
    assert await _state(gateway, B, SO) == before
    assert await _credited(gateway, claim_id) == eur(0)


# --- settling a cancelled order's deposit (follow-up F5) ---------------------------------------
async def test_a_cancelled_orders_paid_deposit_less_the_fee_can_be_refunded(
    gateway: ErpGateway,
) -> None:
    """SO-2026-03001 (B-30001, USD 1,000.00): deposit USD 300.00 invoiced and paid. Cancel with
    a fee of USD 100.00 (a fee invoice, the deposit untouched), then give back paid - fee =
    USD 200.00 through create_refund; `get_order.refunded` reflects exactly that refund."""
    erp: Any = gateway
    fee, key = Money(amount_minor=10_000, currency="USD"), idem_key("settle")
    before = await gateway.get_order(B3, "SO-2026-03001")
    assert before.paid.amount_minor == 30_000, "fixture: the deposit is paid"
    cancelled = await erp.cancel_order(
        B3,
        "SO-2026-03001",
        expected_version=before.version,
        reason_code="buyer_request",
        idempotency_key=key,
        fee=fee,
    )
    assert cancelled.status == "CANCELLED"
    after_cancel = await gateway.get_order(B3, "SO-2026-03001")
    assert after_cancel.refunded == before.refunded  # the cancellation itself refunds nothing
    assert after_cancel.paid == before.paid
    settle = Money(
        amount_minor=after_cancel.paid.amount_minor - fee.amount_minor, currency="USD"
    )  # paid - fee
    refund = await gateway.create_refund(
        B3,
        "SO-2026-03001",
        expected_version=after_cancel.version,
        amount=settle,
        reason="cancellation_settlement",
        idempotency_key=idem_key("settle-refund"),
    )
    assert refund.amount == settle
    final = await gateway.get_order(B3, "SO-2026-03001")
    assert final.refunded.amount_minor == before.refunded.amount_minor + settle.amount_minor
    assert final.version != after_cancel.version
    history = await gateway.get_refund_history(B3, "SO-2026-03001")
    assert [r.amount for r in history if r.amount == settle]  # the refund is in the history
