"""Child process that reads ONE untrusted document and prints its text (M4.2a).

Started by `agent.normalize.attachments.extract_text_bounded` as
`python -I -m agent.normalize.extract_child <pdf|docx|xlsx>`: the file comes on stdin, one JSON
object `{"text": "..."}` goes to stdout, exit code 0. An unknown or missing kind is exit code 2.
A broken file gives "" and is not an error.

The process limits itself (address space, CPU time) after reading its input and before any
parser is imported or sees the data; the parent adds the wall-clock limit and the output cap
and kills the process group. Nothing here reads configuration, the network or the database.
"""

from __future__ import annotations

import contextlib
import io
import json
import resource
import sys
from collections.abc import Callable

CHILD_MEMORY_BYTES = 1024**3
CHILD_CPU_SECONDS = 20
_MAX_EXTRACTED_CHARS = 200_000


class _Lines:
    """Collected text lines; `full` once the character cap is reached."""

    def __init__(self) -> None:
        self._lines: list[str] = []
        self._chars = 0

    @property
    def full(self) -> bool:
        return self._chars >= _MAX_EXTRACTED_CHARS

    def add(self, line: str) -> None:
        self._lines.append(line)
        self._chars += len(line) + 1

    def text(self) -> str:
        return "\n".join(self._lines).replace("\x00", "").strip()[:_MAX_EXTRACTED_CHARS]


def extract_docx_text(data: bytes) -> str:
    """Text of a DOCX file: paragraphs and tables in document order, one table row per line
    with the cells joined by a tab. A broken file gives what was readable (possibly "")."""
    lines = _Lines()
    # python-docx and lxml raise many error types on hostile files: keep what was readable.
    with contextlib.suppress(Exception):
        from docx import Document  # imported after the limits are set
        from docx.table import Table

        document = Document(io.BytesIO(data))
        for block in document.iter_inner_content():
            if lines.full:
                break
            if isinstance(block, Table):
                for row in block.rows:
                    if lines.full:
                        break
                    lines.add("\t".join(cell.text for cell in row.cells))
            elif block.text:
                lines.add(block.text)
    return lines.text()


def extract_xlsx_text(data: bytes) -> str:
    """Text of an XLSX file: per sheet a line `# <title>`, then every non-empty row with the
    cells joined by a tab (stored values, no formulas). A broken file gives what was readable
    (possibly "")."""
    lines = _Lines()
    with contextlib.suppress(Exception):
        from openpyxl import load_workbook  # imported after the limits are set

        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            for sheet in workbook.worksheets:
                if lines.full:
                    break
                lines.add(f"# {sheet.title}")
                # Read the rows as they are stored: a declared size (which a hostile file can
                # set to the whole grid) would pad every row to that width.
                sheet.reset_dimensions()
                for row in sheet.iter_rows(values_only=True):
                    if lines.full:
                        break
                    cells = ["" if value is None else str(value) for value in row]
                    while cells and not cells[-1]:
                        cells.pop()
                    if cells:
                        lines.add("\t".join(cells))
        finally:
            workbook.close()
    return lines.text()


def _extract_pdf_text(data: bytes) -> str:
    from agent.normalize.attachments import extract_pdf_text  # after the limits

    return extract_pdf_text(data)


_EXTRACTORS: dict[str, Callable[[bytes], str]] = {
    "pdf": _extract_pdf_text,
    "docx": extract_docx_text,
    "xlsx": extract_xlsx_text,
}


def _limit(kind: int, value: int) -> None:
    _soft, hard = resource.getrlimit(kind)
    if hard != resource.RLIM_INFINITY:
        value = min(value, hard)
    resource.setrlimit(kind, (value, value))


def limit_resources() -> None:
    """Limit this process for good: address space and CPU time (the kernel ends a process that
    passes the CPU limit; an allocation above the memory limit fails)."""
    _limit(resource.RLIMIT_AS, CHILD_MEMORY_BYTES)
    _limit(resource.RLIMIT_CPU, CHILD_CPU_SECONDS)


def main(argv: list[str]) -> int:
    extractor = _EXTRACTORS.get(argv[1]) if len(argv) == 2 else None
    if extractor is None:
        return 2
    data = sys.stdin.buffer.read()
    limit_resources()
    sys.stdout.write(json.dumps({"text": extractor(data)}))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
