"""Attachment screening (FR-INT-06/07): limits, allowlist, blocked extensions, magic numbers."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.agent_api import agent_module

att: Any = agent_module("normalize.attachments")

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "attachments"
JPEG = (FIXTURES / "damage_photo_1.jpg").read_bytes()
PDF = (FIXTURES / "packing_list.pdf").read_bytes()
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
GIF = b"GIF89a" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MB = 1024 * 1024


def screen(
    filename: str = "file.txt",
    mime: str = "text/plain",
    data: bytes = b"hello",
    *,
    size: int | None = None,
    index: int = 0,
) -> str | None:
    return att.screen_attachment(
        filename=filename,
        mime=mime,
        size=len(data) if size is None else size,
        data=data,
        index=index,
    )


def test_constants() -> None:
    assert att.MAX_ATTACHMENT_BYTES == 15 * MB
    assert att.MAX_ATTACHMENTS == 10
    assert (
        frozenset(
            {
                "image/jpeg",
                "image/png",
                "image/gif",
                "image/webp",
                "application/pdf",
                "text/plain",
                "text/csv",
                DOCX,
                XLSX,
            }
        )
        == att.ALLOWED_MIME
    )


@pytest.mark.parametrize(
    ("filename", "mime", "data"),
    [
        ("a.jpg", "image/jpeg", JPEG),
        ("a.png", "image/png", PNG),
        ("a.gif", "image/gif", GIF),
        ("a.webp", "image/webp", WEBP),
        ("a.pdf", "application/pdf", PDF),
        ("a.txt", "text/plain", b"plain"),
        ("a.csv", "text/csv", b"a,b\n1,2\n"),
        ("a.docx", DOCX, b"PK\x03\x04" + b"\x00" * 20),
        ("a.xlsx", XLSX, b"PK\x03\x04" + b"\x00" * 20),
    ],
)
def test_accepted_types(filename: str, mime: str, data: bytes) -> None:
    assert screen(filename, mime, data) is None


@pytest.mark.parametrize(
    "filename",
    ["invoice.exe", "run.bat", "run.cmd", "x.js", "x.vbs", "x.scr", "video.mov", "INVOICE.EXE"],
)
def test_blocked_extension_is_refused_whatever_the_declared_mime(filename: str) -> None:
    assert screen(filename, "application/pdf", PDF) == "mime_not_allowed"
    assert screen(filename, "text/plain", b"x") == "mime_not_allowed"


@pytest.mark.parametrize("mime", ["video/quicktime", "application/x-msdownload", "text/html"])
def test_mime_outside_the_allowlist_is_refused(mime: str) -> None:
    assert screen("thing.bin", mime, b"x") == "mime_not_allowed"


def test_size_boundary_exactly_the_limit_is_fine() -> None:
    assert screen("a.pdf", "application/pdf", PDF, size=att.MAX_ATTACHMENT_BYTES) is None
    assert screen("a.pdf", "application/pdf", PDF, size=att.MAX_ATTACHMENT_BYTES + 1) == "too_large"


def test_oversized_video_reports_too_large_first() -> None:
    assert screen("video.mov", "video/quicktime", b"", size=40 * MB) == "too_large"


def test_index_boundary() -> None:
    assert screen(index=att.MAX_ATTACHMENTS - 1) is None
    assert screen(index=att.MAX_ATTACHMENTS) == "too_many"
    assert screen(index=att.MAX_ATTACHMENTS + 5) == "too_many"


@pytest.mark.parametrize(
    ("mime", "data"),
    [
        ("image/png", b"this is not an image"),
        ("image/jpeg", PNG),
        ("image/gif", JPEG),
        ("image/webp", PNG),
        ("application/pdf", b"hello"),
        ("application/pdf", JPEG),
        ("image/jpeg", b""),
    ],
)
def test_content_must_match_the_declared_format(mime: str, data: bytes) -> None:
    assert screen("file.bin", mime, data) == "content_mismatch"


def test_attachment_key() -> None:
    ticket = UUID("11111111-2222-3333-4444-555555555555")
    assert att.attachment_key(ticket, "ab" * 32) == f"attachments/{ticket}/{'ab' * 32}"


# --- PDF text ---------------------------------------------------------------------------
def test_pdf_text_is_extracted() -> None:
    text = att.extract_pdf_text(PDF)
    assert "Packing list for PO NH-4471" in text
    assert "12 cartons of oak shelving" in text


@pytest.mark.parametrize(
    "data", [b"", b"not a pdf", PDF[: len(PDF) // 2], b"%PDF-1.4\n" + b"\x00" * 50]
)
def test_broken_pdf_gives_empty_text_and_never_raises(data: bytes) -> None:
    text = att.extract_pdf_text(data)
    assert isinstance(text, str)
    if data in (b"", b"not a pdf"):
        assert text == ""


@settings(max_examples=40, deadline=None)
@given(st.binary(max_size=300))
def test_property_pdf_extraction_never_raises(data: bytes) -> None:
    assert isinstance(att.extract_pdf_text(data), str)


# --- M3 gate round 1: bounded PDF extraction ---------------------------------------------
async def test_the_bounded_extraction_returns_the_text_of_a_real_pdf() -> None:
    text = await att.extract_pdf_text_bounded(PDF)
    assert text is not None
    assert "Packing list for PO NH-4471" in text


def test_the_bounded_extraction_has_a_positive_default_timeout() -> None:
    import inspect

    param = inspect.signature(att.extract_pdf_text_bounded).parameters["timeout_s"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default == att.PDF_TIMEOUT_S
    assert isinstance(att.PDF_TIMEOUT_S, float | int)
    assert 0 < att.PDF_TIMEOUT_S <= 30


async def test_a_blocking_parser_times_out_quickly_and_the_event_loop_stays_responsive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import threading
    import time

    release = threading.Event()

    def blocking(_data: bytes) -> str:
        release.wait(5.0)  # a thread cannot be killed: it is released at the end of the test
        return "never used"

    monkeypatch.setattr(att, "extract_pdf_text", blocking)
    ticks = 0
    stop = False

    async def ticker() -> None:
        nonlocal ticks
        while not stop:
            await asyncio.sleep(0)
            ticks += 1

    task = asyncio.create_task(ticker())
    started = time.monotonic()
    try:
        result = await att.extract_pdf_text_bounded(PDF, timeout_s=0.05)
        elapsed = time.monotonic() - started
    finally:
        stop = True
        await task
        release.set()
    assert result is None
    assert elapsed < 1.0
    assert ticks > 5  # the loop kept running while the parser was stuck


async def test_a_parser_error_gives_none_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_data: bytes) -> str:
        raise RuntimeError("parser exploded")

    monkeypatch.setattr(att, "extract_pdf_text", boom)
    assert await att.extract_pdf_text_bounded(PDF, timeout_s=1.0) is None


async def test_a_fast_parser_result_is_returned_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(att, "extract_pdf_text", lambda _d: "some text")
    assert await att.extract_pdf_text_bounded(b"%PDF-1.4", timeout_s=1.0) == "some text"
