"""Company identity: the seller is 'Harborline Trading Co., Ltd.', Ningbo, Zhejiang, China.

`scripts/odoo/bootstrap_shell.py` runs inside `odoo shell` (no Odoo in this venv), so it is
checked structurally (AST): module-level constants exist, are applied to `env.company`, and agree
with the seller block printed on the PDFs in `data/documents.py`.
"""

from __future__ import annotations

import ast
import io
from pathlib import Path
from typing import Any

import pytest
from documents import SELLER, SELLER_ADDRESS, render_pdf
from pypdf import PdfReader

from erp_gateway.seed import Buyer, Document, Order, OrderLine, Product

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "odoo" / "bootstrap_shell.py"

EXPECTED = {
    "COMPANY_NAME": "Harborline Trading Co., Ltd.",
    "COMPANY_STREET": "188 Jiangnan Road",
    "COMPANY_STREET2": "Yinzhou District",
    "COMPANY_CITY": "Ningbo",
    "COMPANY_ZIP": "315100",
    # Odoo 19's China states use the GB/T 2260 abbreviation as code and the Chinese name
    # (observed in the seeded DB: id 877, code "浙", name "浙江省" = Zhejiang); there is no "ZJ".
    "COMPANY_STATE_CODE": "浙",
    "COMPANY_COUNTRY_CODE": "CN",
}
ADDRESS_LINE = "188 Jiangnan Road, Yinzhou District, Ningbo 315100, Zhejiang, China"


def _tree() -> ast.Module:
    return ast.parse(SCRIPT.read_text(encoding="utf-8"))


def _constants() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for node in _tree().body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                try:
                    out[target.id] = ast.literal_eval(node.value)
                except ValueError:
                    continue
    return out


@pytest.mark.parametrize(("name", "value"), sorted(EXPECTED.items()))
def test_bootstrap_declares_company_constants(name: str, value: str) -> None:
    assert _constants().get(name) == value


def test_bootstrap_applies_every_constant_to_the_company() -> None:
    loaded = {
        n.id for n in ast.walk(_tree()) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    }
    assert set(EXPECTED) <= loaded, set(EXPECTED) - loaded
    text = SCRIPT.read_text(encoding="utf-8")
    assert "env.company" in text
    assert "res.country.state" in text  # state resolved by code + country, not hard-coded id
    assert "country_id" in text
    assert "state_id" in text


def test_bootstrap_sets_company_partner_fields_idempotently() -> None:
    """Idempotent = plain `write`/assignment of constants, never `create` of a company."""
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'env["res.company"].create' not in text
    assert "partner_id" in text  # the company's partner carries the same address


def test_documents_and_bootstrap_agree_on_the_address() -> None:
    c = _constants()
    assert SELLER.startswith(c["COMPANY_NAME"])
    assert SELLER_ADDRESS == ADDRESS_LINE
    for key in ("COMPANY_STREET", "COMPANY_STREET2", "COMPANY_CITY", "COMPANY_ZIP"):
        assert c[key] in SELLER_ADDRESS, key
    assert f"{c['COMPANY_CITY']} {c['COMPANY_ZIP']}" in SELLER_ADDRESS
    assert SELLER_ADDRESS.endswith("Zhejiang, China")
    assert SELLER == "Harborline Trading Co., Ltd. (fictional company, demo data)"


# --------------------------------------------------------------------------- PDFs

FIXTURES = ROOT / "tests" / "fixtures" / "erp"


def _rows(stem: str) -> list[dict[str, Any]]:
    import json

    path = FIXTURES / f"{stem}.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


@pytest.mark.parametrize("doc_type", ["PI", "CI", "PL", "BL_COPY", "COO"])
def test_every_pdf_names_the_company_and_ningbo(doc_type: str) -> None:
    order = next(Order.model_validate(o) for o in _rows("orders") if o["ref"] == "ord-1842")
    buyer = next(Buyer.model_validate(b) for b in _rows("buyers") if b["ref"] == order.buyer_ref)
    products = {p["ref"]: Product.model_validate(p) for p in _rows("products")}
    lines = [
        (OrderLine.model_validate(ln), products[ln["product_ref"]])
        for ln in _rows("order_lines")
        if ln["order_ref"] == order.ref and ln["product_ref"] in products
    ]
    doc = Document.model_validate(
        {
            "ref": f"D-{doc_type}",
            "order_ref": order.ref,
            "doc_type": doc_type,
            "number": "N-1",
            "issued_at": "2026-11-19T09:00:00Z",
        }
    )
    pdf = render_pdf(doc, order, buyer, lines)
    text = " ".join((PdfReader(io.BytesIO(pdf)).pages[0].extract_text() or "").split())
    assert "Harborline Trading Co., Ltd." in text
    assert "Ningbo" in text
    assert ADDRESS_LINE in text
    assert pdf == render_pdf(doc, order, buyer, lines)  # still byte-deterministic
