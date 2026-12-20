"""The overpaid amount of an order: ONE pure function shared by the agent (REF-01 overpayment
facts, m5b-plan §4.7 D-OVERPAY) and commerce-mcp (the server-side policy facts, mcp-tools.md
step 5), so the two cannot drift (N4).

Duck-typed: it reads only `order.status`, `.currency`, `.total`, `.paid`, `.refunded` and, per
invoice, `.kind`, `.amount`, `.purpose`, so this package does not depend on the ERP gateway.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from common.money import Money

CANCELLED = "CANCELLED"
_FEE = "cancellation_fee"


class OrderFacts(Protocol):
    @property
    def status(self) -> str: ...
    @property
    def currency(self) -> str: ...
    @property
    def total(self) -> Money: ...
    @property
    def paid(self) -> Money: ...
    @property
    def refunded(self) -> Money: ...


class InvoiceFacts(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def amount(self) -> Money: ...
    @property
    def purpose(self) -> str: ...


def overpaid(order: OrderFacts, invoices: Iterable[InvoiceFacts]) -> Money:
    """What the buyer paid beyond what is due, not yet given back (ERP facts only):

        max(0, paid - due - refunded)

    due = max(total, sum of invoice amounts) for an order that is not cancelled: a deposit paid
    before invoicing is not an overpayment. For a CANCELLED order (deposit settlement, owner
    decision 2026-12-16) due = the sum of its posted cancellation-fee invoices (0 for a free
    cancel). Credit notes are not invoices. `refunded` (every credit note and refund already
    issued on the order) is SUBTRACTED rather than netted against the invoices: each refund
    books a credit note too, so "invoices net of credits" would leave the overpaid amount
    unchanged after an overpayment refund and let it be paid again. An invoice in another
    currency raises `CurrencyMismatchError` (fails closed)."""
    invoiced = Money.zero(order.currency)
    fees = Money.zero(order.currency)
    for invoice in invoices:
        if invoice.kind == "invoice":
            invoiced = invoiced + invoice.amount
            if invoice.purpose == _FEE:
                fees = fees + invoice.amount
    if order.status == CANCELLED:
        due = fees.amount_minor
    else:
        due = max(order.total.amount_minor, invoiced.amount_minor)
    left = order.paid.amount_minor - due - order.refunded.amount_minor
    return Money(amount_minor=max(0, left), currency=order.currency)


__all__ = ["CANCELLED", "InvoiceFacts", "OrderFacts", "overpaid"]
