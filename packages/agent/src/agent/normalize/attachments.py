"""Attachment screening, storage keys and document text (FR-INT-06). Pure code, no model.

Screening order: size, count, blocked extension / MIME allowlist, then the content must look
like the declared format (magic numbers). A refused file is quarantined: its row keeps name,
declared MIME, size and sha256, but the bytes are not stored and never reach a model.

Text of PDF, DOCX and XLSX files (M4.2a): the parsers read untrusted files, so every document
is parsed in a child process of its own (`agent.normalize.extract_child`) that is killed when
it takes too long or writes too much. `extract_text_bounded` is the entry point.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import signal
import sys
import weakref
import zipfile
from asyncio.subprocess import DEVNULL, PIPE, Process
from collections.abc import Callable
from typing import Any, Literal, cast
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


def image_mime(data: bytes) -> str | None:
    """The image type of the content itself, whatever was declared; None for anything else."""
    return next((mime for mime in sorted(IMAGE_MIME) if _content_matches(mime, data)), None)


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


# --- bounded extraction in a child process (M4.2a) ----------------------------------------
EXTRACT_TIMEOUT_S = 10.0
PDF_TIMEOUT_S = EXTRACT_TIMEOUT_S
MAX_CONCURRENT_EXTRACTIONS = 2
MAX_CHILD_OUTPUT_BYTES = 4 * 1024 * 1024
EXTRACTABLE_MIME = frozenset({PDF_MIME, DOCX_MIME, XLSX_MIME})

# Zip pre-check of DOCX/XLSX, from the sizes the archive declares (zipfile never gives a
# reader more than the declared size of an entry).
MAX_ZIP_ENTRIES = 1000
MAX_ZIP_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_ZIP_RATIO = 100
_ZIP_RATIO_FLOOR_BYTES = 1024 * 1024  # the ratio rule starts above this declared total

ExtractFailure = Literal["timeout", "parse_error", "unsafe_archive"]
PdfFailure = ExtractFailure

# The child: isolated mode (no PYTHON* variables, no current directory on sys.path). The kind
# (`pdf`, `docx`, `xlsx`) is appended as the last argument. Read at call time.
CHILD_ARGV: tuple[str, ...] = (sys.executable, "-I", "-m", "agent.normalize.extract_child")
_CHILD_ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "PYTHONHASHSEED")
_KIND_BY_MIME = {PDF_MIME: "pdf", DOCX_MIME: "docx", XLSX_MIME: "xlsx"}
_READ_CHUNK = 64 * 1024
_REAP_GRACE_S = 2.0

# asyncio.Semaphore belongs to one event loop: one per running loop (one loop per worker).
_SEMAPHORES: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)


class _ExtractionFailed(Exception):
    def __init__(self, reason: ExtractFailure) -> None:
        super().__init__(reason)
        self.reason: ExtractFailure = reason


def zip_precheck(data: bytes) -> bool:
    """True when `data` is a readable zip archive within the limits: at most MAX_ZIP_ENTRIES
    entries, at most MAX_ZIP_UNCOMPRESSED_BYTES declared in total, and (above 1 MiB declared)
    at most MAX_ZIP_RATIO times the compressed size. Reads the directory only. Never raises."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
    except Exception:
        return False
    if len(entries) > MAX_ZIP_ENTRIES:
        return False
    declared = sum(entry.file_size for entry in entries)
    compressed = sum(entry.compress_size for entry in entries)
    if declared > MAX_ZIP_UNCOMPRESSED_BYTES:
        return False
    return declared <= _ZIP_RATIO_FLOOR_BYTES or declared <= MAX_ZIP_RATIO * compressed


def _semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    semaphore = _SEMAPHORES.get(loop)
    if semaphore is None:
        semaphore = _SEMAPHORES[loop] = asyncio.Semaphore(MAX_CONCURRENT_EXTRACTIONS)
    return semaphore


def _child_env() -> dict[str, str]:
    return {name: os.environ[name] for name in _CHILD_ENV_ALLOWLIST if name in os.environ}


async def _feed(process: Process, data: bytes) -> None:
    stdin = process.stdin
    if stdin is None:
        return
    with contextlib.suppress(OSError):  # the child may exit without reading its input
        stdin.write(data)
        await stdin.drain()
    with contextlib.suppress(OSError):
        stdin.close()


async def _read_capped(process: Process) -> bytes:
    stdout = process.stdout
    if stdout is None:
        raise _ExtractionFailed("parse_error")
    output = bytearray()
    while chunk := await stdout.read(_READ_CHUNK):
        output += chunk
        if len(output) > MAX_CHILD_OUTPUT_BYTES:
            raise _ExtractionFailed("parse_error")
    return bytes(output)


async def _kill_and_reap(process: Process) -> None:
    """SIGKILL the child's whole process group (the child leads its own session), then wait
    for the child. The rest of its output is read and dropped: wait() returns only after the
    pipes are closed. Bounded, in case something outside the group still holds the pipe."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        async with asyncio.timeout(_REAP_GRACE_S):
            if process.stdout is not None:
                while await process.stdout.read(_READ_CHUNK):
                    pass
            await process.wait()


async def _run_child(argv: tuple[str, ...], data: bytes, timeout_s: float) -> bytes:
    """Run one child on one document and return its stdout. Whatever happens (timeout, too
    much output, error, cancellation), no process is left behind."""
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=PIPE,
            stdout=PIPE,
            stderr=DEVNULL,
            env=_child_env(),
            start_new_session=True,
        )
    except Exception as err:
        raise _ExtractionFailed("parse_error") from err
    feeder = asyncio.create_task(_feed(process, data))
    finished = False
    try:
        async with asyncio.timeout(timeout_s):
            output = await _read_capped(process)
            code = await process.wait()
        finished = True
    except TimeoutError as err:
        raise _ExtractionFailed("timeout") from err
    finally:
        feeder.cancel()
        await asyncio.gather(feeder, return_exceptions=True)
        if not finished:
            await _kill_and_reap(process)
    if code != 0:
        raise _ExtractionFailed("parse_error")
    return output


def _text_from(output: bytes) -> str:
    loaded: Any = json.loads(output)
    text: Any = cast("dict[str, Any]", loaded).get("text") if isinstance(loaded, dict) else None
    if not isinstance(text, str):
        raise _ExtractionFailed("parse_error")
    # The child is not trusted either: no NUL, no lone surrogates (neither can be stored).
    text = text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    return text[:_MAX_EXTRACTED_CHARS]


async def extract_text_bounded(
    data: bytes,
    mime: str,
    *,
    timeout_s: float = EXTRACT_TIMEOUT_S,
    on_failure: Callable[[ExtractFailure], None] | None = None,
) -> str | None:
    """Text of a PDF, DOCX or XLSX file, parsed in a child process of its own.

    None for a MIME type outside EXTRACTABLE_MIME (no process, `on_failure` not called) and
    when the extraction failed; `on_failure` is then told why: `unsafe_archive` (DOCX/XLSX
    that fails `zip_precheck`; no process is started), `timeout` (the child ran longer than
    `timeout_s`; waiting for one of the MAX_CONCURRENT_EXTRACTIONS places does not count) or
    `parse_error` (the child could not be started, exited non-zero, wrote more than
    MAX_CHILD_OUTPUT_BYTES or something other than `{"text": str}`). A child that timed out
    or wrote too much is killed with its process group and reaped before this returns.
    Never raises. "" is a valid result."""
    kind = _KIND_BY_MIME.get(mime)
    if kind is None:
        return None
    failure: ExtractFailure
    try:
        if kind != "pdf" and not await asyncio.to_thread(zip_precheck, data):
            raise _ExtractionFailed("unsafe_archive")
        async with _semaphore():
            output = await _run_child((*CHILD_ARGV, kind), data, timeout_s)
        return _text_from(output)
    except _ExtractionFailed as err:
        failure = err.reason
    except Exception:
        failure = "parse_error"
    if on_failure is not None:
        on_failure(failure)
    return None


async def extract_pdf_text_bounded(
    data: bytes,
    *,
    timeout_s: float = EXTRACT_TIMEOUT_S,
    on_failure: Callable[[ExtractFailure], None] | None = None,
) -> str | None:
    """`extract_text_bounded` for a PDF."""
    return await extract_text_bounded(data, PDF_MIME, timeout_s=timeout_s, on_failure=on_failure)


__all__ = [
    "ALLOWED_MIME",
    "BLOCKED_EXTENSIONS",
    "CHILD_ARGV",
    "DOCX_MIME",
    "EXTRACTABLE_MIME",
    "EXTRACT_TIMEOUT_S",
    "IMAGE_MIME",
    "MAX_ATTACHMENTS",
    "MAX_ATTACHMENT_BYTES",
    "MAX_CHILD_OUTPUT_BYTES",
    "MAX_CONCURRENT_EXTRACTIONS",
    "MAX_ZIP_ENTRIES",
    "MAX_ZIP_RATIO",
    "MAX_ZIP_UNCOMPRESSED_BYTES",
    "PDF_MIME",
    "PDF_TIMEOUT_S",
    "QUARANTINE_REASONS",
    "XLSX_MIME",
    "ExtractFailure",
    "PdfFailure",
    "attachment_key",
    "extract_pdf_text",
    "extract_pdf_text_bounded",
    "extract_text_bounded",
    "image_mime",
    "screen_attachment",
    "zip_precheck",
]
