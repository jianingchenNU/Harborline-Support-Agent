"""`rag.chunking.rerank_text`: the text the reranker receives for one chunk (M4.4 follow-up).

Owner ruling 2026-12-18: "adopt both changes in plan §6 (short reranker header "title -
section"; ...)". The reranker sees "<document title> — <section path>", a blank line, then
the section text, and NOT the "Document: ... (id version)" / "Effective: ..." lines of the
context header. What is embedded and full-text indexed stays `Chunk.content` (the full
header).

Definition fixed here: `section_path` is a chunk's own `section_path`, whose first element is
the document title; the section part is the rest of the path joined with " > ". A chunk of the
introduction (path of length one) has no section part: the header is the title alone.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.embedder import rag_module
from fakes.kb_cache import corpus_documents


def rerank_text(*args: Any) -> str:
    return str(rag_module("chunking").rerank_text(*args))


def test_title_dash_section_path_blank_line_text() -> None:
    got = rerank_text("Shipping Guide", ("Shipping Guide", "Damage", "Claims"), "Body text.")
    assert got == "Shipping Guide — Damage > Claims\n\nBody text."


def test_a_single_section_level() -> None:
    assert rerank_text("T", ("T", "Duties"), "x") == "T — Duties\n\nx"


def test_the_introduction_has_the_title_alone_as_header() -> None:
    assert rerank_text("Shipping Guide", ("Shipping Guide",), "Intro.") == (
        "Shipping Guide\n\nIntro."
    )


def test_the_dash_is_an_em_dash_with_spaces() -> None:
    got = rerank_text("T", ("T", "S"), "x")
    assert " — " in got
    assert "\u2014" in got


def test_accepts_a_list_as_the_section_path() -> None:
    assert rerank_text("T", ["T", "S"], "x") == "T — S\n\nx"


@given(
    st.text(min_size=1, max_size=20).filter(lambda s: s.strip() == s),
    st.lists(st.text(min_size=1, max_size=15), min_size=1, max_size=3),
    st.text(max_size=60),
)
@settings(max_examples=100, deadline=None)
def test_property_header_then_blank_line_then_the_text_unchanged(
    title: str, rest: list[str], text: str
) -> None:
    got = rerank_text(title, (title, *rest), text)
    assert got.startswith(title)
    assert got.endswith("\n\n" + text)
    assert " > ".join(rest) in got


def test_no_context_header_lines_for_every_chunk_of_the_corpus() -> None:
    chunking = rag_module("chunking")
    checked = 0
    for doc in corpus_documents():
        for chunk in chunking.chunk_document(doc):
            got = chunking.rerank_text(doc.title, chunk.section_path, chunk.text)
            assert got.startswith(doc.title)
            assert got.endswith("\n\n" + chunk.text)
            assert "Document:" not in got.split("\n\n", 1)[0]
            assert f"({doc.doc_id} {doc.version})" not in got.split("\n\n", 1)[0]
            assert "Effective:" not in got.split("\n\n", 1)[0]
            assert "Section:" not in got.split("\n\n", 1)[0]
            assert len(got) < len(chunk.content)  # shorter than the full header + text
            assert chunk.content != got
            checked += 1
    assert checked > 50


def test_embedded_content_keeps_the_full_context_header() -> None:
    """What is embedded and indexed is unchanged: header, blank line, text."""
    chunking = rag_module("chunking")
    doc = next(d for d in corpus_documents() if d.status == "published")
    for chunk in chunking.chunk_document(doc):
        assert chunk.content == chunk.context_header + "\n\n" + chunk.text
        assert chunk.content.startswith(f"Document: {doc.title} ({doc.doc_id} {doc.version})")
        assert "\nEffective: from " in chunk.content


def test_the_function_is_exported_and_pure() -> None:
    chunking = rag_module("chunking")
    assert "rerank_text" in chunking.__all__
    a = chunking.rerank_text("T", ("T", "S"), "x")
    assert a == chunking.rerank_text("T", ("T", "S"), "x")
    with pytest.raises(TypeError):
        chunking.rerank_text("T")  # pyright: ignore[reportCallIssue]
