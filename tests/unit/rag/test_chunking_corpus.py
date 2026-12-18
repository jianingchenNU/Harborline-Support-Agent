"""rag.chunking on the real kb/ corpus.

Owner review 2026-12-17: the KB is about 80 sections; "one section is one chunk (no splitting or
overlap unless a section exceeds the limit)". Every section is far under 500 tokens, so the
number of chunks is the number of non-empty sections, counted here without the implementation.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from fakes.embedder import KB_DIR, rag_module

_HEADING = re.compile(r"^(#{1,6})[ \t]+\S")


def count_non_empty_sections(path: Path) -> int:
    """Plain line scan: front matter off, fenced blocks skipped, every heading line (any
    level) closes the previous section; a section counts when its body has a non-blank line."""
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "---"
    end = lines.index("---", 1)
    body = lines[end + 1 :]
    in_fence = False
    sections: list[list[str]] = [[]]
    for line in body:
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        if not in_fence and _HEADING.match(line):
            sections.append([])
            continue
        sections[-1].append(line)
    return sum(1 for s in sections if any(x.strip() for x in s))


@pytest.fixture(scope="module")
def docs() -> list[Any]:
    return rag_module("documents").load_directory(KB_DIR)


@pytest.fixture(scope="module")
def by_doc(docs: list[Any]) -> dict[tuple[str, str], list[Any]]:
    mod = rag_module("chunking")
    return {(d.doc_id, d.version): mod.chunk_document(d) for d in docs}


def test_every_document_yields_chunks(by_doc: dict[tuple[str, str], list[Any]]) -> None:
    assert len(by_doc) == 14
    for key, chunks in by_doc.items():
        assert chunks, key


def test_no_chunk_exceeds_the_limit(by_doc: dict[tuple[str, str], list[Any]]) -> None:
    limit = rag_module("chunking").MAX_CHUNK_TOKENS
    for chunks in by_doc.values():
        for c in chunks:
            assert c.token_estimate <= limit, c.chunk_id


def test_one_section_is_one_chunk(
    docs: list[Any], by_doc: dict[tuple[str, str], list[Any]]
) -> None:
    sources = {
        (d.doc_id, d.version): p for d, p in zip(docs, sorted(KB_DIR.glob("*.md")), strict=True)
    }
    for key, path in sources.items():
        assert len(by_doc[key]) == count_non_empty_sections(path), path.name


def test_total_is_about_eighty(by_doc: dict[tuple[str, str], list[Any]]) -> None:
    total = sum(len(c) for c in by_doc.values())
    assert 60 <= total <= 130


def test_ids_unique_and_ordinals_contiguous(by_doc: dict[tuple[str, str], list[Any]]) -> None:
    ids = [c.chunk_id for chunks in by_doc.values() for c in chunks]
    assert len(ids) == len(set(ids))
    for (doc_id, version), chunks in by_doc.items():
        assert [c.ordinal for c in chunks] == list(range(len(chunks)))
        assert all(c.chunk_id.startswith(f"{doc_id}:{version}:") for c in chunks)
        assert all(c.section_path[0] for c in chunks)


def test_incoterms_summary_table_is_in_exactly_one_chunk(
    by_doc: dict[tuple[str, str], list[Any]],
) -> None:
    chunks = by_doc[("incoterms-guide", "v3")]
    holding = [c for c in chunks if "| Term |" in c.text]
    assert len(holding) == 1
    lines = holding[0].text.splitlines()
    for term in ("EXW", "FOB Ningbo", "CIF", "DAP", "DDP"):
        assert any(line.startswith(f"| {term} |") for line in lines), term
    assert holding[0].section_path == ("Incoterms & Duties Guide", "Who pays what: summary")


def test_hs_code_chunk_in_customs_faq(by_doc: dict[tuple[str, str], list[Any]]) -> None:
    hits = [c for c in by_doc[("customs-faq", "v2")] if "6912.00" in c.text]
    assert hits
    assert hits[0].context_header.startswith("Document: Customs FAQ (customs-faq v2)")


def test_superseded_version_is_chunked_with_its_end_date(
    by_doc: dict[tuple[str, str], list[Any]],
) -> None:
    chunks = by_doc[("claims-returns-policy", "v4")]
    assert chunks
    for c in chunks:
        assert c.context_header.splitlines()[2] == "Effective: from 2026-01-01 to 2026-10-01"
    current = by_doc[("claims-returns-policy", "v5")]
    assert current[0].context_header.splitlines()[2] == (
        "Effective: from 2026-10-01 until further notice"
    )
