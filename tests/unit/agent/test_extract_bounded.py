"""M4.2a: untrusted-document extraction in a killable child process.

The child is replaced by `tests/fakes/extract_children/fake_child.py` (CHILD_ARGV monkeypatch);
the last tests at the end start the real child.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from fakes.agent_api import agent_module
from fakes.attachments import fixture_bytes
from fakes.ooxml import DOCX_BYTES, DOCX_TEXT, XLSX_BYTES, XLSX_TEXT, plain_zip

att: Any = agent_module("normalize.attachments")

FAKE_CHILD = Path(__file__).resolve().parents[2] / "fakes" / "extract_children" / "fake_child.py"
PDF = fixture_bytes("packing_list.pdf")
FAST = 0.4  # timeout of a stuck fake child; python start-up of a fake child is far below it


@pytest.fixture
def markers(tmp_path: Path) -> Path:
    d = tmp_path / "markers"
    d.mkdir()
    return d


def use_child(monkeypatch: pytest.MonkeyPatch, markers: Path, mode: str) -> None:
    monkeypatch.setattr(att, "CHILD_ARGV", (sys.executable, str(FAKE_CHILD), str(markers), mode))


def child_pids(markers: Path) -> list[int]:
    return [int(p.name) for p in markers.iterdir() if p.name.isdigit()]


def exists(pid: int) -> bool:
    """Process exists and is not a zombie (a killed orphan may wait for init to reap it)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def reaped(pid: int) -> bool:
    """No such pid at all: the parent waited for the child."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


class Failures:
    def __init__(self) -> None:
        self.reasons: list[str] = []

    def __call__(self, reason: str) -> None:
        self.reasons.append(reason)


# --- result and failure reasons ---------------------------------------------------------
@pytest.mark.parametrize("mime_attr", ["PDF_MIME", "DOCX_MIME", "XLSX_MIME"])
async def test_the_child_gets_the_bytes_on_stdin_and_the_kind_as_last_argument(
    monkeypatch: pytest.MonkeyPatch, markers: Path, mime_attr: str
) -> None:
    use_child(monkeypatch, markers, "echo")
    failures = Failures()
    data = PDF if mime_attr == "PDF_MIME" else DOCX_BYTES  # zip pre-check passes for DOCX
    if mime_attr == "XLSX_MIME":
        data = XLSX_BYTES
    kind = {"PDF_MIME": "pdf", "DOCX_MIME": "docx", "XLSX_MIME": "xlsx"}[mime_attr]
    text = await att.extract_text_bounded(
        data, getattr(att, mime_attr), timeout_s=5.0, on_failure=failures
    )
    assert text == f"ok:{kind}:" + data.decode("latin-1").replace("\x00", "")  # NUL removed
    assert failures.reasons == []
    assert len(child_pids(markers)) == 1  # one process per document


async def test_an_empty_text_is_a_valid_result(
    monkeypatch: pytest.MonkeyPatch, markers: Path
) -> None:
    use_child(monkeypatch, markers, "echo_raw")
    failures = Failures()
    assert await att.extract_text_bounded(b"", att.PDF_MIME, on_failure=failures) == ""
    assert failures.reasons == []


async def test_a_mime_outside_the_extractable_set_starts_no_process(
    monkeypatch: pytest.MonkeyPatch, markers: Path
) -> None:
    use_child(monkeypatch, markers, "echo")
    failures = Failures()
    for mime in ("text/plain", "image/png", "application/zip", ""):
        assert await att.extract_text_bounded(b"x", mime, on_failure=failures) is None
    assert failures.reasons == []
    assert child_pids(markers) == []


@pytest.mark.parametrize(
    "mode", ["exit_nonzero", "invalid_json", "no_text_key", "text_not_string", "big_output"]
)
async def test_a_bad_child_gives_parse_error_and_leaves_no_process(
    monkeypatch: pytest.MonkeyPatch, markers: Path, mode: str
) -> None:
    use_child(monkeypatch, markers, mode)
    failures = Failures()
    started = time.monotonic()
    result = await att.extract_text_bounded(PDF, att.PDF_MIME, timeout_s=5.0, on_failure=failures)
    elapsed = time.monotonic() - started
    assert result is None
    assert failures.reasons == ["parse_error"]
    (pid,) = child_pids(markers)
    assert reaped(pid)
    if mode == "big_output":
        assert elapsed < 4.0  # killed as soon as the cap was passed, not at the timeout


async def test_a_child_that_never_finishes_times_out_and_is_killed_and_reaped(
    monkeypatch: pytest.MonkeyPatch, markers: Path
) -> None:
    use_child(monkeypatch, markers, "sleep_forever")
    failures = Failures()
    started = time.monotonic()
    result = await att.extract_text_bounded(PDF, att.PDF_MIME, timeout_s=FAST, on_failure=failures)
    assert result is None
    assert failures.reasons == ["timeout"]
    assert time.monotonic() - started < 3.0
    (pid,) = child_pids(markers)
    assert reaped(pid)


async def test_a_child_that_ignores_sigterm_is_still_killed(
    monkeypatch: pytest.MonkeyPatch, markers: Path
) -> None:
    use_child(monkeypatch, markers, "ignore_sigterm")
    failures = Failures()
    started = time.monotonic()
    assert (
        await att.extract_text_bounded(PDF, att.PDF_MIME, timeout_s=FAST, on_failure=failures)
        is None
    )
    assert failures.reasons == ["timeout"]
    assert time.monotonic() - started < 3.0
    (pid,) = child_pids(markers)
    assert reaped(pid)


async def test_the_whole_process_group_is_killed(
    monkeypatch: pytest.MonkeyPatch, markers: Path
) -> None:
    use_child(monkeypatch, markers, "grandchild")
    assert await att.extract_text_bounded(PDF, att.PDF_MIME, timeout_s=1.0) is None
    (pid,) = child_pids(markers)
    assert reaped(pid)
    (grand,) = [int(n.split("-")[1]) for n in os.listdir(markers) if n.startswith("grandchild-")]
    for _ in range(40):
        if not exists(grand):
            break
        await asyncio.sleep(0.05)
    assert not exists(grand)


async def test_a_function_never_raises_even_if_the_child_cannot_be_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(att, "CHILD_ARGV", ("/nonexistent/python", "-I"))
    failures = Failures()
    assert await att.extract_text_bounded(PDF, att.PDF_MIME, on_failure=failures) is None
    assert failures.reasons == ["parse_error"]


async def test_on_failure_is_optional(monkeypatch: pytest.MonkeyPatch, markers: Path) -> None:
    use_child(monkeypatch, markers, "invalid_json")
    assert await att.extract_text_bounded(PDF, att.PDF_MIME, timeout_s=5.0) is None


# --- the point of M4.2a: a stuck document does not disable extraction ----------------------
async def test_the_next_good_document_is_extracted_at_once_after_a_timeout(
    monkeypatch: pytest.MonkeyPatch, markers: Path
) -> None:
    use_child(monkeypatch, markers, "echo_or_stuck")
    assert await att.extract_text_bounded(b"STUCK", att.PDF_MIME, timeout_s=FAST) is None
    started = time.monotonic()
    text = await att.extract_text_bounded(b"good", att.PDF_MIME, timeout_s=5.0)
    assert text == "ok:good"
    assert time.monotonic() - started < FAST * 4


async def test_stuck_documents_at_the_same_time_do_not_block_a_good_one(
    monkeypatch: pytest.MonkeyPatch, markers: Path
) -> None:
    use_child(monkeypatch, markers, "echo_or_stuck")
    failures = Failures()
    jobs = [
        att.extract_text_bounded(b"STUCK", att.PDF_MIME, timeout_s=FAST, on_failure=failures)
        for _ in range(4)
    ]
    jobs.append(att.extract_text_bounded(b"good", att.PDF_MIME, timeout_s=5.0))
    started = time.monotonic()
    results = await asyncio.gather(*jobs)
    assert results == [None, None, None, None, "ok:good"]
    assert failures.reasons == ["timeout"] * 4
    assert time.monotonic() - started < 6.0
    assert all(reaped(p) for p in child_pids(markers))


async def test_at_most_two_children_run_at_the_same_time(
    monkeypatch: pytest.MonkeyPatch, markers: Path
) -> None:
    assert att.MAX_CONCURRENT_EXTRACTIONS == 2
    use_child(monkeypatch, markers, "slow_echo")
    results = await asyncio.gather(
        *(att.extract_text_bounded(PDF, att.PDF_MIME, timeout_s=10.0) for _ in range(6))
    )
    assert results == ["ok"] * 6
    spans = []
    for name in os.listdir(markers):
        start, end = (float(x) for x in (markers / name).read_text().split())
        spans.append((start, end))
    assert len(spans) == 6
    events = sorted([(s, 1) for s, _ in spans] + [(e, -1) for _, e in spans])
    running = peak = 0
    for _t, delta in events:
        running += delta
        peak = max(peak, running)
    assert peak == 2


# --- environment, output limits ----------------------------------------------------------
async def test_the_child_environment_is_an_allowlist(
    monkeypatch: pytest.MonkeyPatch, markers: Path
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db")
    monkeypatch.setenv("LANG", "C.UTF-8")
    use_child(monkeypatch, markers, "env_dump")
    dumped = await att.extract_text_bounded(PDF, att.PDF_MIME, timeout_s=5.0)
    assert dumped is not None
    env = json.loads(dumped)
    assert "ANTHROPIC_API_KEY" not in env
    assert "DATABASE_URL" not in env
    assert "sk-secret" not in dumped
    # Python may add LC_CTYPE; nothing outside this set may get through.
    assert set(env) <= {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "PYTHONHASHSEED"}


async def test_the_returned_text_is_capped_and_has_no_nul(
    monkeypatch: pytest.MonkeyPatch, markers: Path
) -> None:
    use_child(monkeypatch, markers, "huge_text")
    text = await att.extract_text_bounded(PDF, att.PDF_MIME, timeout_s=5.0)
    assert text is not None
    assert len(text) <= 200_000
    assert "\x00" not in text
    assert text.startswith("a")


# --- the pre-check runs in the parent, before any process ----------------------------------
@pytest.mark.parametrize("mime_attr", ["DOCX_MIME", "XLSX_MIME"])
@pytest.mark.parametrize(
    "data",
    [
        b"PK\x03\x04" + bytes(range(200)),  # starts like a zip, is not one
        plain_zip({f"f{i}": b"" for i in range(1001)}),  # too many entries
        plain_zip({"big": bytes(5 * 1024 * 1024)}),  # ratio far above 100
    ],
    ids=["not_a_zip", "too_many_entries", "ratio"],
)
async def test_an_unsafe_archive_is_refused_without_starting_a_child(
    monkeypatch: pytest.MonkeyPatch, markers: Path, mime_attr: str, data: bytes
) -> None:
    use_child(monkeypatch, markers, "echo")
    failures = Failures()
    result = await att.extract_text_bounded(data, getattr(att, mime_attr), on_failure=failures)
    assert result is None
    assert failures.reasons == ["unsafe_archive"]
    assert child_pids(markers) == []


async def test_a_pdf_is_not_zip_checked(monkeypatch: pytest.MonkeyPatch, markers: Path) -> None:
    use_child(monkeypatch, markers, "echo_raw")
    failures = Failures()
    assert await att.extract_text_bounded(PDF, att.PDF_MIME, on_failure=failures) is not None
    assert failures.reasons == []


# --- the real child ---------------------------------------------------------------------
async def test_a_real_pdf_goes_through_the_real_child() -> None:
    failures = Failures()
    text = await att.extract_text_bounded(PDF, att.PDF_MIME, on_failure=failures)
    assert text is not None
    assert "Packing list for PO NH-4471" in text
    assert failures.reasons == []


async def test_a_real_docx_goes_through_the_real_child() -> None:
    failures = Failures()
    text = await att.extract_text_bounded(DOCX_BYTES, att.DOCX_MIME, on_failure=failures)
    assert text == DOCX_TEXT
    assert failures.reasons == []


async def test_a_real_xlsx_goes_through_the_real_child() -> None:
    failures = Failures()
    text = await att.extract_text_bounded(XLSX_BYTES, att.XLSX_MIME, on_failure=failures)
    assert text == XLSX_TEXT
    assert failures.reasons == []
