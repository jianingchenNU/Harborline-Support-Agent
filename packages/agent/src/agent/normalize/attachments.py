"""Attachment screening, storage keys and PDF text (FR-INT-06). Pure code, no model.

Screening order: size, count, blocked extension / MIME allowlist, then the content must look
like the declared format (magic numbers). A refused file is quarantined: its row keeps name,
declared MIME, size and sha256, but the bytes are not stored and never reach a model.
DOCX/XLSX are stored but not extracted until M4.2.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Literal
from uuid import UUID

from pypdf import PdfReader

MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024
MAX_ATTACHMENTS = 10

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF_MIME = "application/pdf"
IMAGE_MIME = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})
TEXT_MIME = frozenset({"text/plain", "text/csv"})
ALLOWED_MIME = frozenset({*IMAGE_MIME, *TEXT_MIME, PDF_MIME, DOCX_MIME, XLSX_MIME})

# Refused whatever MIME type the sender declared: executables, scripts, shortcuts, video.
BLOCKED_EXTENSIONS = frozenset(
    {
        "exe", "bat", "cmd", "com", "scr", "pif", "cpl", "msi", "msp", "dll", "sys", "lnk",
        "js", "jse", "vbs", "vbe", "wsf", "wsh", "hta", "ps1", "psm1", "jar", "sh", "reg",
        "mov", "mp4", "avi", "mkv", "wmv", "webm", "html", "htm", "svg", "iso", "img",
    }
)  # fmt: skip

QUARANTINE_REASONS = ("too_large", "too_many", "mime_not_allowed", "content_mismatch")

_ZIP = b"PK\x03\x04"
_TEXT_PROBE = 8192
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_MAX_PDF_PAGES = 200
_MAX_EXTRACTED_CHARS = 200_000


def _extension(filename: str) -> str:
    name = filename.strip().rstrip(". ").lower()
    return name.rsplit(".", 1)[-1] if "." in name else ""


def _content_matches(mime: str, data: bytes) -> bool:
    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if mime == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if mime == PDF_MIME:
        return data.startswith(b"%PDF-")
    if mime in (DOCX_MIME, XLSX_MIME):
        return data.startswith(_ZIP)
    # Text: binary content does not pass as text (UTF-16 with a BOM is text).
    head = data[:_TEXT_PROBE]
    return head.startswith(_UTF16_BOMS) or b"\x00" not in head


def screen_attachment(
    *, filename: str, mime: str, size: int, data: bytes, index: int
) -> str | None:
    """`None` when the file is accepted, else the quarantine reason. `index` is 0-based."""
    if size > MAX_ATTACHMENT_BYTES:
        return "too_large"
    if index >= MAX_ATTACHMENTS:
        return "too_many"
    declared = mime.strip().lower()
    if _extension(filename) in BLOCKED_EXTENSIONS or declared not in ALLOWED_MIME:
        return "mime_not_allowed"
    if not _content_matches(declared, data):
        return "content_mismatch"
    return None


def attachment_key(ticket_id: UUID, sha256_hex: str) -> str:
    """Object key of an accepted attachment: `attachments/<ticket id>/<sha256>`."""
    return f"attachments/{ticket_id}/{sha256_hex}"


def extract_pdf_text(data: bytes) -> str:
    """Text of a PDF, page by page; a broken, encrypted or empty file gives what was readable
    (possibly ""), never an error."""
    if not data.startswith(b"%PDF-"):
        return ""
    pages: list[str] = []
    total = 0
    # pypdf raises many error types on hostile files: keep what was readable up to there.
    with contextlib.suppress(Exception):
        reader = PdfReader(io.BytesIO(data), strict=False)
        for number, page in enumerate(reader.pages):
            if number >= _MAX_PDF_PAGES or total >= _MAX_EXTRACTED_CHARS:
                break
            text = page.extract_text() or ""
            pages.append(text)
            total += len(text)
    return "\n".join(pages).replace("\x00", "").strip()[:_MAX_EXTRACTED_CHARS]


# --- bounded extraction (M3 gate round 1) -------------------------------------------------
PDF_TIMEOUT_S = 10.0
PdfFailure = Literal["timeout", "parse_error"]

# One dedicated worker: a parser stuck on a hostile file cannot be killed and keeps this thread
# until it ends, so it must not be able to use up the default thread pool. While it is stuck,
# later PDFs wait behind it and time out (their text stays empty; nothing else is affected).
_PDF_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf-extract")


def _parse_pdf(data: bytes) -> str:
    return extract_pdf_text(data)  # looked up at call time


async def extract_pdf_text_bounded(
    data: bytes,
    *,
    timeout_s: float = PDF_TIMEOUT_S,
    on_failure: Callable[[PdfFailure], None] | None = None,
) -> str | None:
    """`extract_pdf_text` off the event loop with a time limit. None when the parser did not
    finish in `timeout_s` seconds (waiting for the single parser thread included) or raised;
    `on_failure` is then told which of the two it was. Never raises. "" is a valid result."""
    future = asyncio.get_running_loop().run_in_executor(_PDF_EXECUTOR, _parse_pdf, data)
    failure: PdfFailure
    try:
        return await asyncio.wait_for(future, timeout=timeout_s)
    except TimeoutError:
        failure = "timeout"  # a parser that already started keeps running until it ends
    except Exception:
        failure = "parse_error"
    if on_failure is not None:
        on_failure(failure)
    return None


__all__ = [
    "ALLOWED_MIME",
    "BLOCKED_EXTENSIONS",
    "DOCX_MIME",
    "IMAGE_MIME",
    "MAX_ATTACHMENTS",
    "MAX_ATTACHMENT_BYTES",
    "PDF_MIME",
    "PDF_TIMEOUT_S",
    "QUARANTINE_REASONS",
    "XLSX_MIME",
    "PdfFailure",
    "attachment_key",
    "extract_pdf_text",
    "extract_pdf_text_bounded",
    "screen_attachment",
]
