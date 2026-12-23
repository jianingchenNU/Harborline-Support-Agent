"""M4.2a: `agent.normalize.extract_child` (pure extractors, limits, CLI) and `zip_precheck`."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.agent_api import agent_module
from fakes.attachments import fixture_bytes
from fakes.ooxml import (
    DOCX_BYTES,
    DOCX_TEXT,
    XLSX_BYTES,
    XLSX_TEXT,
    build_docx,
    build_xlsx,
    forge_zip_sizes,
    plain_zip,
)

att: Any = agent_module("normalize.attachments")


class _Child:
    """Imports `agent.normalize.extract_child` at first use, so a missing module fails the
    tests that need it and not the collection of the file."""

    def __getattr__(self, name: str) -> Any:
        return getattr(agent_module("normalize.extract_child"), name)


child: Any = _Child()

MIB = 1024 * 1024
PDF = fixture_bytes("packing_list.pdf")
CAP = 200_000


# --- zip_precheck -------------------------------------------------------------------------
def test_zip_limits_are_the_agreed_constants() -> None:
    assert att.MAX_ZIP_ENTRIES == 1000
    assert att.MAX_ZIP_UNCOMPRESSED_BYTES == 50 * MIB
    assert att.MAX_ZIP_RATIO == 100


@pytest.mark.parametrize("data", [DOCX_BYTES, XLSX_BYTES])
def test_a_normal_office_file_passes(data: bytes) -> None:
    assert att.zip_precheck(data) is True


def test_a_small_highly_compressible_file_is_exempt_from_the_ratio_rule() -> None:
    data = plain_zip({"a.txt": bytes(900 * 1024)})  # ratio about 1000, under 1 MiB in total
    assert att.zip_precheck(data) is True


def test_a_large_highly_compressible_file_fails_the_ratio_rule() -> None:
    assert att.zip_precheck(plain_zip({"a.txt": bytes(5 * MIB)})) is False


def test_a_forged_zip_bomb_header_fails() -> None:
    bomb = forge_zip_sizes(plain_zip({"bomb.bin": b"x" * 10}), file_size=60 * MIB)
    assert att.zip_precheck(bomb) is False


def test_the_uncompressed_total_limit_is_exact_when_the_ratio_is_fine() -> None:
    base = plain_zip({"a.bin": b"x" * 10}, compress=False)
    at_limit = forge_zip_sizes(base, file_size=50 * MIB, compress_size=50 * MIB)
    over = forge_zip_sizes(base, file_size=50 * MIB + 1, compress_size=50 * MIB + 1)
    assert att.zip_precheck(at_limit) is True
    assert att.zip_precheck(over) is False


def test_the_sum_over_all_entries_counts() -> None:
    base = plain_zip({"a": b"x", "b": b"y", "c": b"z"}, compress=False)
    each = 20 * MIB  # three entries of 20 MiB: 60 MiB in total, ratio 1
    forged = forge_zip_sizes(base, file_size=each, compress_size=each)
    assert att.zip_precheck(forged) is False


def test_the_entry_count_limit_is_exact() -> None:
    assert att.zip_precheck(plain_zip({f"f{i}": b"" for i in range(1000)})) is True
    assert att.zip_precheck(plain_zip({f"f{i}": b"" for i in range(1001)})) is False


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"hello",
        b"PK\x03\x04",
        PDF,
        DOCX_BYTES[: len(DOCX_BYTES) // 2],  # central directory cut off
        DOCX_BYTES.replace(b"PK\x01\x02", b"XXXX"),  # central directory corrupted
    ],
)
def test_not_a_zip_or_a_corrupt_one_fails(data: bytes) -> None:
    assert att.zip_precheck(data) is False


@settings(max_examples=60, deadline=None)
@given(st.binary(max_size=400))
def test_property_zip_precheck_never_raises_on_random_bytes(data: bytes) -> None:
    assert isinstance(att.zip_precheck(data), bool)


@settings(max_examples=60, deadline=None)
@given(st.integers(0, len(DOCX_BYTES) - 1), st.integers(0, 255))
def test_property_zip_precheck_never_raises_on_a_mutated_archive(pos: int, byte: int) -> None:
    mutated = DOCX_BYTES[:pos] + bytes([byte]) + DOCX_BYTES[pos + 1 :]
    assert isinstance(att.zip_precheck(mutated), bool)


# --- DOCX and XLSX text -------------------------------------------------------------------
def test_docx_paragraphs_and_table_in_document_order() -> None:
    assert child.extract_docx_text(DOCX_BYTES) == DOCX_TEXT


def test_xlsx_sheets_in_order_with_cached_values() -> None:
    assert child.extract_xlsx_text(XLSX_BYTES) == XLSX_TEXT


def test_xlsx_empty_rows_are_skipped_and_a_formula_gives_its_cached_value() -> None:
    data = build_xlsx([("S", [["a", None, "b"], [], [5, ("formula", "A2+1", 6)]])])
    assert child.extract_xlsx_text(data) == "# S\na\t\tb\n5\t6"


@pytest.mark.parametrize("fn", ["extract_docx_text", "extract_xlsx_text"])
@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not a zip",
        PDF,
        # the bytes hold the time the file was built: not a stable id (pytest workers compare ids)
        pytest.param(DOCX_BYTES[:100], id="docx-cut"),
        plain_zip({"x.txt": b"hi"}),
    ],
)
def test_a_broken_file_gives_empty_text_and_never_raises(fn: str, data: bytes) -> None:
    assert getattr(child, fn)(data) == ""


def test_a_docx_is_not_read_as_an_xlsx_and_the_other_way_round() -> None:
    assert child.extract_xlsx_text(DOCX_BYTES) == ""
    assert child.extract_docx_text(XLSX_BYTES) == ""


def test_docx_text_stops_at_the_cap() -> None:
    data = build_docx([("p", "x" * 1000)] * 400)
    text = child.extract_docx_text(data)
    assert 0 < len(text) <= CAP


def test_xlsx_text_stops_at_the_cap() -> None:
    data = build_xlsx([("S", [["y" * 1000] for _ in range(400)])])
    text = child.extract_xlsx_text(data)
    assert 0 < len(text) <= CAP


@pytest.mark.parametrize("fn", ["extract_docx_text", "extract_xlsx_text"])
@settings(max_examples=30, deadline=None)
@given(st.binary(max_size=300))
def test_property_extractors_never_raise(fn: str, data: bytes) -> None:
    assert isinstance(getattr(child, fn)(data), str)


# --- the real child as a process ----------------------------------------------------------
def run_child(kind: str, data: bytes) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-m", "agent.normalize.extract_child", kind],
        input=data,
        capture_output=True,
        timeout=30,
        check=False,
    )


def test_child_limits_are_the_agreed_constants() -> None:
    assert child.CHILD_MEMORY_BYTES == 1024**3
    assert child.CHILD_CPU_SECONDS == 20


@pytest.mark.parametrize(
    ("kind", "data", "expected"),
    [("docx", DOCX_BYTES, DOCX_TEXT), ("xlsx", XLSX_BYTES, XLSX_TEXT)],
)
def test_the_child_prints_one_json_object_and_exits_0(
    kind: str, data: bytes, expected: str
) -> None:
    done = run_child(kind, data)
    assert done.returncode == 0
    assert json.loads(done.stdout) == {"text": expected}


def test_the_child_reads_a_pdf() -> None:
    done = run_child("pdf", PDF)
    assert done.returncode == 0
    assert "Packing list for PO NH-4471" in json.loads(done.stdout)["text"]


@pytest.mark.parametrize("kind", ["pdf", "docx", "xlsx"])
def test_the_child_gives_empty_text_for_garbage(kind: str) -> None:
    done = run_child(kind, b"garbage")
    assert done.returncode == 0
    assert json.loads(done.stdout) == {"text": ""}


@pytest.mark.parametrize("kind", ["txt", "", "PDF"])
def test_an_unknown_kind_exits_2(kind: str) -> None:
    assert run_child(kind, b"x").returncode == 2
