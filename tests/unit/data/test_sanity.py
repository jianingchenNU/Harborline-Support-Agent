"""data/sanity.py: pre-seed sanity check of a build dir (credit invariant, totals, references).

Synthetic build dirs are written with the `erp_gateway.seed` models, so the files have exactly
the shape of `data/build/*.jsonl`. Only the files the check reads are written.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from erp_gateway.seed import CreditNote, Invoice, Order, OrderLine, Payment, SeedRecord

SANITY = Path(__file__).resolve().parents[3] / "data" / "sanity.py"
NOW = datetime(2026, 12, 1, tzinfo=UTC)
SO = "SO-2026-10001"


def _order(ref: str = SO, total: int = 465_120, currency: str = "EUR") -> Order:
    return Order(
        ref=ref,
        so_no=ref,
        buyer_ref="B-1",
        po_no="PO-1",
        date_order=NOW,
        currency=currency,
        incoterm="FOB",
        payment_terms="100% T/T before shipment",
        status="DELIVERED",
        amount_total_minor=total,
    )


def _line(order: str = SO, n: int = 1, qty: int = 10, price: int = 100) -> OrderLine:
    return OrderLine(
        ref=f"{order}-L{n:03d}",
        order_ref=order,
        product_ref="P-1",
        qty=qty,
        price_unit_minor=price,
        subtotal_minor=qty * price,
    )


def _invoice(order: str = SO, amount: int = 465_120, currency: str = "EUR") -> Invoice:
    return Invoice(
        ref=f"INV-{order}-DEP",
        order_ref=order,
        kind="deposit",
        date=NOW,
        currency=currency,
        amount_minor=amount,
    )


def _payment(invoice: str, amount: int, currency: str = "EUR", n: int = 1) -> Payment:
    return Payment(
        ref=f"PAY-{invoice}-{n}",
        invoice_ref=invoice,
        date=NOW,
        currency=currency,
        amount_minor=amount,
        anomaly=None,
    )


def _note(
    n: int, amount: int, order: str = SO, currency: str = "EUR", source: str | None = None
) -> CreditNote:
    return CreditNote(
        ref=f"CN-{n}",
        order_ref=order,
        date=NOW,
        currency=currency,
        amount_minor=amount,
        reason="cancellation adjustment",
        source_invoice=source or f"C{n}",
    )


def write(build: Path, **files: list[Any]) -> Path:
    """Write `<stem>.jsonl` per keyword; stems not given are written empty."""
    build.mkdir(parents=True, exist_ok=True)
    stems = ("orders", "order_lines", "invoices", "payments", "credit_notes")
    for stem in stems:
        records: list[SeedRecord] = files.get(stem, [])
        text = "".join(r.model_dump_json() + "\n" for r in records)
        (build / f"{stem}.jsonl").write_text(text, encoding="utf-8")
    return build


def good_build(tmp_path: Path) -> Path:
    """One fully paid 465120 order, one note of 100000: consistent in every respect."""
    inv = _invoice()
    return write(
        tmp_path / "good",
        orders=[_order()],
        order_lines=[_line(qty=4651, price=100), _line(n=2, qty=1, price=20)],
        invoices=[inv],
        payments=[_payment(inv.ref, 465_120)],
        credit_notes=[_note(1, 100_000)],
    )


def check(build: Path) -> list[str]:
    from sanity import check_build

    return check_build(build)


# --------------------------------------------------------------------------- passing cases


def test_consistent_build_has_no_violations(tmp_path: Path) -> None:
    assert check(good_build(tmp_path)) == []


def test_credit_exactly_equal_to_paid_is_allowed(tmp_path: Path) -> None:
    inv = _invoice()
    build = write(
        tmp_path / "b",
        orders=[_order()],
        order_lines=[_line(qty=4651, price=100), _line(n=2, qty=1, price=20)],
        invoices=[inv],
        payments=[_payment(inv.ref, 465_120)],
        credit_notes=[_note(1, 300_000), _note(2, 165_120)],
    )
    assert check(build) == []


def test_order_without_credit_notes_passes(tmp_path: Path) -> None:
    inv = _invoice()
    build = write(
        tmp_path / "b",
        orders=[_order(total=1000)],
        order_lines=[_line(qty=10, price=100)],
        invoices=[inv],
        payments=[_payment(inv.ref, 1000)],
    )
    assert check(build) == []


# --------------------------------------------------------------------------- credit invariant


def test_two_notes_each_equal_to_the_order_total_are_over_credited(tmp_path: Path) -> None:
    """Mirrors the real defect: two notes of 465120 on a fully paid 465120 order."""
    inv = _invoice()
    build = write(
        tmp_path / "bad",
        orders=[_order()],
        order_lines=[_line(qty=4651, price=100), _line(n=2, qty=1, price=20)],
        invoices=[inv],
        payments=[_payment(inv.ref, 465_120)],
        credit_notes=[_note(1, 465_120), _note(2, 465_120)],
    )
    violations = check(build)
    assert len(violations) == 1
    assert f"{SO} credited 930240 > paid 465120" in violations[0]


def test_unpaid_order_cannot_be_credited(tmp_path: Path) -> None:
    inv = _invoice()
    build = write(
        tmp_path / "b",
        orders=[_order(total=1000)],
        order_lines=[_line(qty=10, price=100)],
        invoices=[inv],
        credit_notes=[_note(1, 1)],
    )
    assert [f"{SO} credited 1 > paid 0" in v for v in check(build)] == [True]


def test_paid_is_summed_over_all_invoices_and_payments_of_the_order(tmp_path: Path) -> None:
    dep = _invoice(amount=300)
    bal = Invoice(
        ref=f"INV-{SO}-BAL",
        order_ref=SO,
        kind="balance",
        date=NOW,
        currency="EUR",
        amount_minor=700,
    )
    build = write(
        tmp_path / "b",
        orders=[_order(total=1000)],
        order_lines=[_line(qty=10, price=100)],
        invoices=[dep, bal],
        payments=[_payment(dep.ref, 300), _payment(bal.ref, 500, n=1), _payment(bal.ref, 100, n=2)],
        credit_notes=[_note(1, 450), _note(2, 450)],
    )
    assert check(build) == []  # 900 paid, 900 credited
    build = write(
        tmp_path / "c",
        orders=[_order(total=1000)],
        order_lines=[_line(qty=10, price=100)],
        invoices=[dep, bal],
        payments=[_payment(dep.ref, 300), _payment(bal.ref, 500, n=1), _payment(bal.ref, 100, n=2)],
        credit_notes=[_note(1, 450), _note(2, 451)],
    )
    assert any(f"{SO} credited 901 > paid 900" in v for v in check(build))


def test_each_over_credited_order_is_reported_once(tmp_path: Path) -> None:
    so2 = "SO-2026-10002"
    i1, i2 = _invoice(), _invoice(so2, 1000)
    build = write(
        tmp_path / "b",
        orders=[_order(), _order(so2, 1000)],
        order_lines=[
            _line(qty=4651, price=100),
            _line(n=2, qty=1, price=20),
            _line(so2, qty=10, price=100),
        ],
        invoices=[i1, i2],
        payments=[_payment(i1.ref, 465_120), _payment(i2.ref, 1000)],
        credit_notes=[
            _note(1, 465_120),
            _note(2, 1),
            _note(3, 1000, order=so2),
            _note(4, 1000, order=so2),
        ],
    )
    violations = check(build)
    assert len(violations) == 2
    assert any(SO in v and "credited 465121 > paid 465120" in v for v in violations)
    assert any(so2 in v and "credited 2000 > paid 1000" in v for v in violations)


# --------------------------------------------------------------------------- totals and references


def test_order_total_must_equal_sum_of_lines(tmp_path: Path) -> None:
    inv = _invoice()
    build = write(
        tmp_path / "b",
        orders=[_order(total=1001)],
        order_lines=[_line(qty=10, price=100)],
        invoices=[inv],
        payments=[_payment(inv.ref, 1001)],
    )
    violations = check(build)
    assert len(violations) == 1
    assert SO in violations[0]
    assert "1001" in violations[0]
    assert "1000" in violations[0]


def test_credit_note_for_a_missing_order_is_reported(tmp_path: Path) -> None:
    inv = _invoice()
    build = write(
        tmp_path / "b",
        orders=[_order(total=1000)],
        order_lines=[_line(qty=10, price=100)],
        invoices=[inv],
        payments=[_payment(inv.ref, 1000)],
        credit_notes=[_note(7, 10, order="SO-2026-99999")],
    )
    violations = check(build)
    assert len(violations) == 1
    assert "CN-7" in violations[0]
    assert "SO-2026-99999" in violations[0]


def test_credit_note_currency_must_match_the_order(tmp_path: Path) -> None:
    inv = _invoice()
    build = write(
        tmp_path / "b",
        orders=[_order(total=1000)],
        order_lines=[_line(qty=10, price=100)],
        invoices=[inv],
        payments=[_payment(inv.ref, 1000)],
        credit_notes=[_note(8, 10, currency="USD")],
    )
    violations = check(build)
    assert len(violations) == 1
    assert "CN-8" in violations[0]
    assert "USD" in violations[0]
    assert "EUR" in violations[0]


def test_violations_are_human_readable_strings(tmp_path: Path) -> None:
    inv = _invoice()
    build = write(
        tmp_path / "b",
        orders=[_order(total=999)],
        order_lines=[_line(qty=10, price=100)],
        invoices=[inv],
        credit_notes=[_note(1, 5, order="SO-X", currency="USD")],
    )
    violations = check(build)
    assert violations
    assert all(isinstance(v, str) and v for v in violations)


# --------------------------------------------------------------------------- CLI


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SANITY), *args], capture_output=True, text=True, check=False
    )


def test_cli_exits_zero_on_a_clean_build(tmp_path: Path) -> None:
    proc = _cli(str(good_build(tmp_path)))
    assert proc.returncode == 0, proc.stderr


def test_cli_exits_one_and_prints_the_violations(tmp_path: Path) -> None:
    inv = _invoice()
    build = write(
        tmp_path / "bad",
        orders=[_order()],
        order_lines=[_line(qty=4651, price=100), _line(n=2, qty=1, price=20)],
        invoices=[inv],
        payments=[_payment(inv.ref, 465_120)],
        credit_notes=[_note(1, 465_120), _note(2, 465_120)],
    )
    proc = _cli(str(build))
    assert proc.returncode == 1
    assert f"{SO} credited 930240 > paid 465120" in proc.stdout + proc.stderr
