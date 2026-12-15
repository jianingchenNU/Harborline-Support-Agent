"""M1.8: deterministic export-document PDFs (data/documents.py)."""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from documents import MAX_LINES, generate_all, render_pdf
from pypdf import PdfReader

from erp_gateway.seed import Buyer, Document, Order, OrderLine, Product

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "erp"


def _rows(stem: str) -> list[dict[str, Any]]:
    path = FIXTURES / f"{stem}.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _ctx() -> tuple[Order, Buyer, list[tuple[OrderLine, Product]]]:
    orders = {o["ref"]: Order.model_validate(o) for o in _rows("orders")}
    order = orders["ord-1842"]
    buyer = next(Buyer.model_validate(b) for b in _rows("buyers") if b["ref"] == order.buyer_ref)
    products = {p["ref"]: Product.model_validate(p) for p in _rows("products")}
    lines = [
        (OrderLine.model_validate(ln), products[ln["product_ref"]])
        for ln in _rows("order_lines")
        if ln["order_ref"] == order.ref and ln["product_ref"] in products
    ]
    assert lines
    return order, buyer, lines


def _doc(doc_type: str, number: str = "XX-2026-01842") -> Document:
    return Document.model_validate(
        {
            "ref": f"DOC-{doc_type}",
            "order_ref": "ord-1842",
            "doc_type": doc_type,
            "number": number,
            "issued_at": "2026-11-19T09:00:00Z",
        }
    )


def _text(pdf: bytes) -> str:
    reader = PdfReader(io.BytesIO(pdf))
    assert len(reader.pages) == 1
    return " ".join((reader.pages[0].extract_text() or "").split())


@pytest.mark.parametrize("doc_type", ["PI", "CI", "PL", "BL_COPY", "COO"])
def test_pdf_is_valid_and_names_document_order_and_demo(doc_type: str) -> None:
    order, buyer, lines = _ctx()
    pdf = render_pdf(_doc(doc_type, "DOCNO-77"), order, buyer, lines)
    assert pdf.startswith(b"%PDF")
    text = _text(pdf)
    assert "DOCNO-77" in text
    assert order.so_no in text
    assert "demo" in text.lower()


def test_same_inputs_give_identical_bytes() -> None:
    order, buyer, lines = _ctx()
    assert render_pdf(_doc("CI"), order, buyer, lines) == render_pdf(
        _doc("CI"), order, buyer, lines
    )


def test_different_numbers_give_different_bytes() -> None:
    order, buyer, lines = _ctx()
    a = render_pdf(_doc("CI", "A-1"), order, buyer, lines)
    assert a != render_pdf(_doc("CI", "A-2"), order, buyer, lines)


def test_packing_list_has_no_prices_and_commercial_invoice_has_the_total() -> None:
    order, buyer, lines = _ctx()
    pl = _text(render_pdf(_doc("PL"), order, buyer, lines))
    ci = _text(render_pdf(_doc("CI"), order, buyer, lines))
    assert "Unit price" not in pl
    assert "Total:" not in pl
    assert "11,000.00 EUR" not in pl
    assert "Unit price" in ci
    assert "Total: 11,000.00 EUR" in ci


def test_more_than_twelve_lines_prints_a_summary_line() -> None:
    order, buyer, lines = _ctx()
    many = [lines[i % len(lines)] for i in range(MAX_LINES + 5)]
    text = _text(render_pdf(_doc("CI"), order, buyer, many))
    assert "... and 5 more lines" in text
    assert "more lines" not in _text(render_pdf(_doc("CI"), order, buyer, lines))


def _build_copy(tmp_path: Path) -> Path:
    build = tmp_path / "build"
    shutil.copytree(FIXTURES, build)
    return build


def test_generate_all_writes_one_pdf_per_document_with_an_order(tmp_path: Path) -> None:
    build, out = _build_copy(tmp_path), tmp_path / "docs"
    order_refs = {o["ref"] for o in _rows("orders")}
    docs = [d for d in _rows("documents") if d["order_ref"] in order_refs]
    assert docs
    assert generate_all(build, out) == len(docs)
    assert sorted(p.name for p in out.glob("*.pdf")) == sorted(f"{d['ref']}.pdf" for d in docs)
    assert all(p.read_bytes().startswith(b"%PDF") for p in out.glob("*.pdf"))


def test_documents_of_unknown_orders_are_skipped(tmp_path: Path) -> None:
    build, out = _build_copy(tmp_path), tmp_path / "docs"
    with (build / "documents.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({**_rows("documents")[0], "ref": "DOC-GHOST", "order_ref": "nope"}))
        fh.write("\n")
    generate_all(build, out)
    assert not (out / "DOC-GHOST.pdf").exists()


def test_second_run_writes_nothing(tmp_path: Path) -> None:
    build, out = _build_copy(tmp_path), tmp_path / "docs"
    assert generate_all(build, out) > 0
    assert generate_all(build, out) == 0


def test_a_changed_pdf_on_disk_is_rewritten(tmp_path: Path) -> None:
    build, out = _build_copy(tmp_path), tmp_path / "docs"
    generate_all(build, out)
    victim = sorted(out.glob("*.pdf"))[0]
    good = victim.read_bytes()
    victim.write_bytes(b"tampered")
    assert generate_all(build, out) == 1
    assert victim.read_bytes() == good
