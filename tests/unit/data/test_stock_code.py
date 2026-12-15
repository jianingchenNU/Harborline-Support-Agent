"""Owner-approved fix: numeric StockCode cells arrive from the xlsx as floats (python-calamine);
`str(20750.0)` produced SKUs like '[20750.0]'. `stock_code_from_cell` normalises them."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from transform_online_retail import (
    TransformConfig,
    read_online_retail,
    stock_code_from_cell,
    transform,
)

FEATURES = Path(__file__).resolve().parents[3] / "features"


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        (20750.0, "20750"),
        (37446.0, "37446"),
        (20977, "20977"),
        ("85123A", "85123A"),
        (" 85123A ", "85123A"),
        ("20750", "20750"),
        (0.0, "0"),
    ],
)
def test_stock_code_examples(cell: object, expected: str) -> None:
    assert stock_code_from_cell(cell) == expected


def test_non_integral_float_is_plain_str() -> None:
    assert stock_code_from_cell(12.5) == "12.5"


@pytest.mark.parametrize("cell", [True, False, None, b"123", [1], {"a": 1}, Decimal(5)])
def test_other_types_raise_type_error(cell: object) -> None:
    with pytest.raises(TypeError):
        stock_code_from_cell(cell)


@given(n=st.integers(0, 10**9), as_float=st.booleans())
@settings(deadline=None)
def test_integral_cells_give_digits_only(n: int, as_float: bool) -> None:
    out = stock_code_from_cell(float(n) if as_float else n)
    assert out == str(n)
    assert out.isdigit()
    assert not out.endswith(".0")


@given(
    code=st.from_regex(r"[0-9]{4,6}[A-Z]{0,2}", fullmatch=True),
    pad=st.sampled_from(["", " ", "  "]),
)
@settings(deadline=None)
def test_strings_are_stripped_and_otherwise_kept(code: str, pad: str) -> None:
    assert stock_code_from_cell(f"{pad}{code}{pad}") == code


# ----------------------------------------------------------------- reader + transform level


class _FakeSheet:
    def __init__(self, rows: list[list[Any]]) -> None:
        self._rows = rows

    def to_python(self) -> list[list[Any]]:
        return self._rows


class _FakeWorkbook:
    rows: ClassVar[list[list[Any]]] = []

    @classmethod
    def from_path(cls, _path: str) -> _FakeWorkbook:
        return cls()

    def get_sheet_by_name(self, _name: str) -> _FakeSheet:
        return _FakeSheet(self.rows)


HEADER = ["Invoice", "StockCode", "Description", "Quantity", "InvoiceDate", "Price",
          "Customer ID", "Country"]  # fmt: skip


def _cells() -> list[list[Any]]:
    when = datetime(2010, 1, 5, 10, 1)  # noqa: DTZ001
    # python-calamine yields numeric cells as float, text cells as str
    return [
        HEADER,
        [540000, 37446.0, "COFFEE MUG WHITE GLAZED", 24.0, when, 2.55, 12000.0, "United Kingdom"],
        [540000, "85123A", "HEART TEA LIGHT HOLDER", 12, when, 3.4, 12000.0, "United Kingdom"],
        [540000, 20977.0, "PAPER LANTERN SMALL", 24, when, 1.95, 12000.0, "United Kingdom"],
        [540000, " 20750 ", "RED RETROSPOT LAMP", 6, when, 3.0, 12000.0, "United Kingdom"],
    ]


def test_reader_normalises_numeric_stock_code_cells(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import python_calamine

    _FakeWorkbook.rows = _cells()
    monkeypatch.setattr(python_calamine, "CalamineWorkbook", _FakeWorkbook)
    rows = list(read_online_retail(Path("ignored.xlsx"), ["Year 2009-2010"]))
    assert [r.stock_code for r in rows] == ["37446", "85123A", "20977", "20750"]


def test_transform_never_emits_dot_zero_skus(
    monkeypatch: pytest.MonkeyPatch, hs_map: dict[str, str]
) -> None:
    import python_calamine

    _FakeWorkbook.rows = _cells()
    monkeypatch.setattr(python_calamine, "CalamineWorkbook", _FakeWorkbook)
    rows = list(read_online_retail(Path("ignored.xlsx"), ["s"]))
    out: Any = transform(rows, TransformConfig(), hs_map)
    assert {p.sku for p in out["products"]} == {"37446", "85123A", "20977", "20750"}
    for p in out["products"]:
        assert p.ref == f"P-{p.sku}"
    dumped = [r.model_dump(mode="json") for recs in out.values() for r in recs]
    assert dumped
    assert not [
        v
        for rec in dumped
        for k, v in rec.items()
        if isinstance(v, str) and k in {"ref", "sku", "product_ref"} and re.search(r"\.0\b", v)
    ]
    assert not any("[" in p.name for p in out["products"])


def test_fixture_products_cover_feature_skus_without_dot_zero(
    built: dict[str, list[Any]],
) -> None:
    skus = {p.sku for p in built["products"]}
    assert {"37446", "85123A"} <= skus  # SKUs used in features/ (06_refund_approval, 04, 08)
    assert "20977" in skus  # requested by the owner (features/08 uses it as buyer B-20977)
    assert not [s for s in skus if s.endswith(".0")]
    for recs in built.values():
        for rec in recs:
            for k in ("ref", "sku", "product_ref"):
                v = getattr(rec, k, None)
                assert not (isinstance(v, str) and v.endswith(".0")), (rec.ref, k, v)


def test_feature_skus_exist_in_features() -> None:
    text = "\n".join(p.read_text(encoding="utf-8") for p in FEATURES.glob("*.feature"))
    assert '"37446"' in text
    assert "85123A" in text
