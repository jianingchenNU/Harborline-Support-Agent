# ruff: noqa: E501
"""Hand-built minimal DOCX and XLSX files (zipfile + OOXML strings), so the fixtures do not
depend on python-docx or openpyxl writers."""

from __future__ import annotations

import io
import struct
import zipfile
from xml.sax.saxutils import escape

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'

DocBlock = tuple[str, object]  # ("p", "text") or ("t", [["a", "b"], ["c", "d"]])


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


def _para(text: str) -> str:
    return f'<w:p><w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'


def build_docx(blocks: list[DocBlock]) -> bytes:
    body = ""
    for kind, value in blocks:
        if kind == "p":
            body += _para(str(value))
        else:
            rows: list[list[str]] = value  # type: ignore[assignment]
            body += "<w:tbl><w:tblPr/>"
            for row in rows:
                body += "<w:tr>" + "".join(f"<w:tc>{_para(c)}</w:tc>" for c in row) + "</w:tr>"
            body += "</w:tbl>"
    document = f'{_XML}<w:document xmlns:w="{_W}"><w:body>{body}</w:body></w:document>'
    return _zip(
        {
            "[Content_Types].xml": (
                f'{_XML}<Types xmlns="{_CT}">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                "</Types>"
            ),
            "_rels/.rels": (
                f'{_XML}<Relationships xmlns="{_REL}"><Relationship Id="rId1" '
                f'Type="{_R}/officeDocument" Target="word/document.xml"/></Relationships>'
            ),
            "word/document.xml": document,
        }
    )


Cell = str | int | tuple[str, str, int]  # text, number, or ("formula", "12*2", cached value)


def build_xlsx(sheets: list[tuple[str, list[list[Cell | None]]]]) -> bytes:
    strings: list[str] = []

    def sst(text: str) -> int:
        if text not in strings:
            strings.append(text)
        return strings.index(text)

    sheet_xml: list[str] = []
    for _title, rows in sheets:
        out = ""
        for r, row in enumerate(rows, start=1):
            cells = ""
            for c, cell in enumerate(row):
                if cell is None:
                    continue
                ref = f"{chr(ord('A') + c)}{r}"
                if isinstance(cell, str):
                    cells += f'<c r="{ref}" t="s"><v>{sst(cell)}</v></c>'
                elif isinstance(cell, int):
                    cells += f'<c r="{ref}"><v>{cell}</v></c>'
                else:
                    cells += f'<c r="{ref}"><f>{escape(cell[1])}</f><v>{cell[2]}</v></c>'
            if cells:
                out += f'<row r="{r}">{cells}</row>'
        sheet_xml.append(f'{_XML}<worksheet xmlns="{_S}"><sheetData>{out}</sheetData></worksheet>')
    files: dict[str, str] = {
        "[Content_Types].xml": (
            f'{_XML}<Types xmlns="{_CT}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            + "".join(
                f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                for i in range(1, len(sheets) + 1)
            )
            + '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            "</Types>"
        ),
        "_rels/.rels": (
            f'{_XML}<Relationships xmlns="{_REL}"><Relationship Id="rId1" '
            f'Type="{_R}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
        ),
        "xl/workbook.xml": (
            f'{_XML}<workbook xmlns="{_S}" xmlns:r="{_R}"><sheets>'
            + "".join(
                f'<sheet name="{escape(t)}" sheetId="{i}" r:id="rId{i}"/>'
                for i, (t, _r) in enumerate(sheets, start=1)
            )
            + "</sheets></workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            f'{_XML}<Relationships xmlns="{_REL}">'
            + "".join(
                f'<Relationship Id="rId{i}" Type="{_R}/worksheet" Target="worksheets/sheet{i}.xml"/>'
                for i in range(1, len(sheets) + 1)
            )
            + f'<Relationship Id="rId{len(sheets) + 1}" Type="{_R}/sharedStrings" '
            'Target="sharedStrings.xml"/></Relationships>'
        ),
        "xl/sharedStrings.xml": (
            f'{_XML}<sst xmlns="{_S}" count="{len(strings)}" uniqueCount="{len(strings)}">'
            + "".join(f'<si><t xml:space="preserve">{escape(s)}</t></si>' for s in strings)
            + "</sst>"
        ),
    }
    for i, xml in enumerate(sheet_xml, start=1):
        files[f"xl/worksheets/sheet{i}.xml"] = xml
    return _zip(files)


DOCX_BLOCKS: list[DocBlock] = [
    ("p", "First paragraph: order NH-4471"),
    ("t", [["SKU", "Qty"], ["OAK-10", "12"]]),
    ("p", "Last paragraph: thanks"),
]
DOCX_BYTES = build_docx(DOCX_BLOCKS)
DOCX_TEXT = "First paragraph: order NH-4471\nSKU\tQty\nOAK-10\t12\nLast paragraph: thanks"

XLSX_BYTES = build_xlsx(
    [
        ("Orders", [["SKU", "Qty"], ["OAK-10", 12]]),
        ("Totals", [["Total", ("formula", "12*2", 24)]]),
    ]
)
XLSX_TEXT = "# Orders\nSKU\tQty\nOAK-10\t12\n# Totals\nTotal\t24"


def forge_zip_sizes(data: bytes, *, file_size: int, compress_size: int | None = None) -> bytes:
    """Rewrite the declared sizes in every central-directory header (no content is touched)."""
    out = bytearray(data)
    pos = out.find(b"PK\x01\x02")
    while pos != -1:
        if compress_size is not None:
            struct.pack_into("<I", out, pos + 20, compress_size)
        struct.pack_into("<I", out, pos + 24, file_size)
        pos = out.find(b"PK\x01\x02", pos + 4)
    return bytes(out)


def plain_zip(entries: dict[str, bytes], *, compress: bool = True) -> bytes:
    buf = io.BytesIO()
    method = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, content in entries.items():
            z.writestr(name, content)
    return buf.getvalue()
