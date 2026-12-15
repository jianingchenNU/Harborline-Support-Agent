"""Small, deterministic export-document PDFs for the seeded trade documents (data.md §2.8).

`render_pdf` is pure: the same inputs always give the same bytes (`invariant=1` pins
reportlab's timestamps and document id), so `make seed` stays reproducible.
Usage: `python data/documents.py <build_dir> <out_dir>` writes `<out_dir>/<doc ref>.pdf`.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from collections import defaultdict
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from common.money import Money
from erp_gateway.seed import Buyer, Document, Order, OrderLine, Product

TITLES = {
    "PI": "PROFORMA INVOICE",
    "CI": "COMMERCIAL INVOICE",
    "PL": "PACKING LIST",
    "BL_COPY": "BILL OF LADING (NON-NEGOTIABLE COPY)",
    "COO": "CERTIFICATE OF ORIGIN",
    "TEST_REPORT": "TEST REPORT",
}
SELLER = "Harborline Trading Co., Ltd. (fictional company, demo data)"
SELLER_ADDRESS = "188 Jiangnan Road, Yinzhou District, Ningbo 315100, Zhejiang, China"
MAX_LINES = 12


def _minor(amount: int, currency: str) -> str:
    return f"{Money(amount_minor=amount, currency=currency).to_decimal():,} {currency}"


def render_pdf(
    doc: Document,
    order: Order,
    buyer: Buyer,
    lines: list[tuple[OrderLine, Product]],
) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setTitle(f"{doc.doc_type} {doc.number}")
    c.setAuthor("Harborline demo seed")
    _width, height = A4
    y = height - 60
    c.setFont("Helvetica-Bold", 14)
    c.drawString(50, y, TITLES.get(doc.doc_type, doc.doc_type))
    c.setFont("Helvetica", 9)
    for text in (
        SELLER,
        SELLER_ADDRESS,
        f"Document no.: {doc.number}",
        f"Issued: {doc.issued_at.strftime('%Y-%m-%d %H:%M')} UTC",
        f"Sales order: {order.so_no}    Buyer PO: {order.po_no or '-'}",
        f"Buyer: {buyer.name} ({buyer.country})",
        f"Incoterm: {order.incoterm}    Payment terms: {order.payment_terms}",
    ):
        y -= 16
        c.drawString(50, y, text)
    if doc.doc_type in ("PI", "CI", "PL"):
        y -= 26
        c.setFont("Helvetica-Bold", 9)
        c.drawString(50, y, "SKU")
        c.drawString(130, y, "Description")
        c.drawString(380, y, "Qty")
        if doc.doc_type != "PL":
            c.drawString(430, y, "Unit price")
        c.setFont("Helvetica", 8)
        for line, product in lines[:MAX_LINES]:
            y -= 14
            c.drawString(50, y, product.sku)
            c.drawString(130, y, product.name[:45])
            c.drawRightString(410, y, str(line.qty))
            if doc.doc_type != "PL":
                c.drawString(430, y, _minor(line.price_unit_minor, order.currency))
        if len(lines) > MAX_LINES:
            y -= 14
            c.drawString(50, y, f"... and {len(lines) - MAX_LINES} more lines")
        if doc.doc_type != "PL":
            y -= 22
            c.setFont("Helvetica-Bold", 9)
            c.drawString(50, y, f"Total: {_minor(order.amount_total_minor, order.currency)}")
    c.setFont("Helvetica-Oblique", 7)
    c.drawString(50, 40, "Generated demo document. Not a real commercial document.")
    c.showPage()
    c.save()
    return buf.getvalue()


def _read(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def generate_all(build_dir: Path, out_dir: Path) -> int:
    """Write one PDF per document; returns the number of files written (unchanged ones skipped)."""
    products = {p.ref: p for p in map(Product.model_validate, _read(build_dir / "products.jsonl"))}
    buyers = {b.ref: b for b in map(Buyer.model_validate, _read(build_dir / "buyers.jsonl"))}
    orders = {o.ref: o for o in map(Order.model_validate, _read(build_dir / "orders.jsonl"))}
    lines: dict[str, list[tuple[OrderLine, Product]]] = defaultdict(list)
    for ln in map(OrderLine.model_validate, _read(build_dir / "order_lines.jsonl")):
        if ln.product_ref in products:
            lines[ln.order_ref].append((ln, products[ln.product_ref]))
    out_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for doc in map(Document.model_validate, _read(build_dir / "documents.jsonl")):
        order = orders.get(doc.order_ref)
        if order is None or order.buyer_ref not in buyers:
            continue
        pdf = render_pdf(doc, order, buyers[order.buyer_ref], lines[order.ref])
        target = out_dir / f"{doc.ref}.pdf"
        if target.exists() and target.read_bytes() == pdf:
            continue
        target.write_bytes(pdf)
        written += 1
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build_dir", type=Path)
    parser.add_argument("out_dir", type=Path)
    args = parser.parse_args(argv)
    n = generate_all(args.build_dir, args.out_dir)
    print(f"documents: {n} PDF(s) written to {args.out_dir}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
