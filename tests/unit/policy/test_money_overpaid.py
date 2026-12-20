# ruff: noqa: PT018
"""M5.4e T-OVP-1, formula part: `policy.money.overpaid(order, invoices)` is the single function
of the overpaid amount (m5b-plan §4.7 D-OVERPAY, N4); commerce-mcp's `_overpaid` calls it.

Owner decisions (quoted): agent decision 25 "overpayment facts deferred to M5b"; M2 gate round 2
R2 (2026-12-16): "for a CANCELLED order due = the sum of its posted cancellation-fee invoices (0
for a free cancel) ... any other order keeps max(total, invoiced)"; "money is int minor units".

The reference below is written independently of the production code, from the documented
formula:

    overpaid = max(0, paid - due - refunded), due = max(total, sum of invoice amounts) for an
    order that is not CANCELLED, else the sum of its cancellation-fee invoices.

`overpaid(order, invoices) -> Money` reads only `order.status`, `.currency`, `.total`, `.paid`,
`.refunded` and, per invoice, `.kind` ("invoice" | "credit_note"; credit notes are ignored),
`.amount`, `.purpose` ("sale" | "cancellation_fee"). `policy` must not import `erp_gateway`
(the module is duck-typed), so the tests pass plain objects.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from common.money import CurrencyMismatchError, Money

SETTINGS = settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
REPO = Path(__file__).resolve().parents[3]


def overpaid(order: Any, invoices: list[Any]) -> Money:
    module = importlib.import_module("policy.money")
    return module.overpaid(order, invoices)


def eur(minor: int) -> Money:
    return Money(amount_minor=minor, currency="EUR")


def order(
    *, total: int, paid: int, refunded: int = 0, status: str = "DELIVERED", cur: str = "EUR"
) -> Any:
    return SimpleNamespace(
        status=status,
        currency=cur,
        total=Money(amount_minor=total, currency=cur),
        paid=Money(amount_minor=paid, currency=cur),
        refunded=Money(amount_minor=refunded, currency=cur),
    )


def invoice(amount: int, *, kind: str = "invoice", purpose: str = "sale", cur: str = "EUR") -> Any:
    return SimpleNamespace(
        kind=kind, purpose=purpose, amount=Money(amount_minor=amount, currency=cur)
    )


def reference(o: Any, invoices: list[Any]) -> int:
    invoiced = sum(i.amount.amount_minor for i in invoices if i.kind == "invoice")
    fees = sum(
        i.amount.amount_minor
        for i in invoices
        if i.kind == "invoice" and i.purpose == "cancellation_fee"
    )
    due = fees if o.status == "CANCELLED" else max(o.total.amount_minor, invoiced)
    return max(0, o.paid.amount_minor - due - o.refunded.amount_minor)


# --- the table ----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("o", "invoices", "expected"),
    [
        # the 06 world: worth 16,000.00, invoiced 16,000.00, paid 18,400.00
        (order(total=1_600_000, paid=1_840_000), [invoice(1_600_000)], 240_000),
        # paid exactly what is due
        (order(total=1_600_000, paid=1_600_000), [invoice(1_600_000)], 0),
        # a deposit before invoicing is not an overpayment
        (order(total=1_000_000, paid=300_000), [], 0),
        # invoiced above the total: due is the invoiced amount
        (order(total=1_000_000, paid=1_300_000), [invoice(1_200_000)], 100_000),
        # invoices below the total: due is the total
        (order(total=1_000_000, paid=1_300_000), [invoice(400_000)], 300_000),
        # a prior refund is subtracted, so the same overpayment cannot be paid twice
        (order(total=1_000_000, paid=1_300_000, refunded=100_000), [invoice(1_000_000)], 200_000),
        (order(total=1_000_000, paid=1_300_000, refunded=300_000), [invoice(1_000_000)], 0),
        (order(total=1_000_000, paid=1_300_000, refunded=900_000), [invoice(1_000_000)], 0),
        # two invoices add up; a credit note is not an invoice
        (
            order(total=500_000, paid=1_000_000),
            [invoice(400_000), invoice(300_000), invoice(250_000, kind="credit_note")],
            300_000,
        ),
        # CANCELLED: only the cancellation-fee invoices are due
        (order(total=1_000_000, paid=1_000_000, status="CANCELLED"), [], 1_000_000),
        (
            order(total=1_000_000, paid=1_000_000, status="CANCELLED"),
            [invoice(150_000, purpose="cancellation_fee")],
            850_000,
        ),
        (
            order(total=1_000_000, paid=1_000_000, status="CANCELLED"),
            [invoice(1_000_000), invoice(150_000, purpose="cancellation_fee")],
            850_000,
        ),
        (
            order(total=1_000_000, paid=1_000_000, status="CANCELLED", refunded=400_000),
            [invoice(150_000, purpose="cancellation_fee")],
            450_000,
        ),
        # nothing paid
        (order(total=1_000_000, paid=0), [invoice(1_000_000)], 0),
    ],
)
def test_the_formula_on_a_table_of_orders(o: Any, invoices: list[Any], expected: int) -> None:
    got = overpaid(o, invoices)
    assert isinstance(got, Money) and got.currency == o.currency
    assert got.amount_minor == expected == reference(o, invoices)


def test_another_currency_among_the_invoices_fails_closed() -> None:
    with pytest.raises(CurrencyMismatchError):
        overpaid(order(total=100, paid=500), [invoice(100, cur="USD")])


# --- properties (int minor units) ----------------------------------------------------------------
MINOR = st.integers(min_value=0, max_value=10**9)
STATUSES = st.sampled_from(
    ["DELIVERED", "IN_PRODUCTION", "PENDING_DEPOSIT", "CANCELLED", "SHIPPED"]
)


@st.composite
def worlds(draw: st.DrawFn) -> tuple[Any, list[Any]]:
    cur = draw(st.sampled_from(["EUR", "USD", "JPY"]))
    invoices = [
        invoice(
            draw(MINOR),
            kind=draw(st.sampled_from(["invoice", "invoice", "credit_note"])),
            purpose=draw(st.sampled_from(["sale", "cancellation_fee"])),
            cur=cur,
        )
        for _ in range(draw(st.integers(0, 4)))
    ]
    o = order(
        total=draw(MINOR),
        paid=draw(MINOR),
        refunded=draw(MINOR),
        status=draw(STATUSES),
        cur=cur,
    )
    return o, invoices


@SETTINGS
@given(worlds())
def test_equals_the_documented_formula_and_is_never_negative(world: tuple[Any, list[Any]]) -> None:
    o, invoices = world
    got = overpaid(o, invoices)
    assert type(got.amount_minor) is int and got.amount_minor >= 0
    assert got.amount_minor == reference(o, invoices)


@SETTINGS
@given(worlds(), st.integers(min_value=1, max_value=10**6))
def test_more_paid_never_lowers_it_and_more_refunded_never_raises_it(
    world: tuple[Any, list[Any]], delta: int
) -> None:
    o, invoices = world
    base = overpaid(o, invoices).amount_minor
    more_paid = order(
        total=o.total.amount_minor,
        paid=o.paid.amount_minor + delta,
        refunded=o.refunded.amount_minor,
        status=o.status,
        cur=o.currency,
    )
    more_refunded = order(
        total=o.total.amount_minor,
        paid=o.paid.amount_minor,
        refunded=o.refunded.amount_minor + delta,
        status=o.status,
        cur=o.currency,
    )
    assert overpaid(more_paid, invoices).amount_minor >= base
    assert overpaid(more_refunded, invoices).amount_minor <= base


@SETTINGS
@given(worlds())
def test_paying_out_the_overpaid_amount_leaves_nothing_to_pay_out_again(
    world: tuple[Any, list[Any]],
) -> None:
    o, invoices = world
    first = overpaid(o, invoices).amount_minor
    after = order(
        total=o.total.amount_minor,
        paid=o.paid.amount_minor,
        refunded=o.refunded.amount_minor + first,
        status=o.status,
        cur=o.currency,
    )
    assert overpaid(after, invoices).amount_minor == 0


# --- one function: policy owns it, commerce-mcp calls it ------------------------------------------
def test_policy_money_does_not_depend_on_the_erp_gateway_or_the_tool_server() -> None:
    source = (REPO / "packages" / "policy" / "src" / "policy" / "money.py").read_text("utf-8")
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
        elif isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
    assert not roots & {"erp_gateway", "commerce_mcp", "agent"}


def test_commerce_mcp_computes_the_overpaid_amount_with_the_shared_function() -> None:
    path = REPO / "services" / "commerce-mcp" / "src" / "commerce_mcp" / "writes.py"
    source = path.read_text("utf-8")
    tree = ast.parse(source)
    imports_it = any(
        isinstance(n, ast.ImportFrom)
        and n.module == "policy.money"
        and "overpaid" in {a.name for a in n.names}
        for n in ast.walk(tree)
    )
    assert imports_it, "writes.py must import overpaid from policy.money"
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id in {"overpaid", "_overpaid"}
    ]
    assert calls, "writes.py must call the overpaid amount"
    # the formula's parts are gone from commerce-mcp: one copy only
    assert "cancellation_fee" not in source
    assert "max(order.total.amount_minor" not in source


def test_the_agent_does_not_carry_a_second_copy_of_the_formula() -> None:
    root = REPO / "packages" / "agent" / "src" / "agent"
    offenders = [
        str(p.relative_to(REPO))
        for p in root.rglob("*.py")
        if "cancellation_fee" in p.read_text("utf-8")
    ]
    assert offenders == []
