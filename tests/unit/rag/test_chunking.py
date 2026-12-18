"""rag.chunking on synthetic documents.

Owner review 2026-12-17: "one section is one chunk (no splitting or overlap unless a section
exceeds the limit)". Owner decision: "Contextual headers are deterministic (document title +
section path + effective dates)."
"""

from __future__ import annotations

import hashlib
import itertools
import math
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from fakes.embedder import rag_module

TITLE = "Test Doc"


def make_doc(body: str, *, effective_to: datetime | None = None, **over: Any) -> Any:
    fields: dict[str, Any] = {
        "doc_id": "test-doc",
        "title": TITLE,
        "version": "v1",
        "status": "published",
        "effective_from": datetime(2026, 1, 1, tzinfo=UTC),
        "effective_to": effective_to,
        "lang": "en",
        "tags": ("t",),
        "body": body,
        "content_sha256": "0" * 64,
    }
    fields.update(over)
    return rag_module("documents").KbDocument(**fields)


def chunks(body: str, **kw: Any) -> list[Any]:
    return rag_module("chunking").chunk_document(make_doc(body, **kw))


def para(tag: str, size: int) -> str:
    """A one-line paragraph of about `size` bytes whose words are unique to `tag`."""
    words: list[str] = []
    n = 0
    while sum(len(w) + 1 for w in words) < size:
        words.append(f"{tag}{n}")
        n += 1
    return " ".join(words)


def table(rows: int, tag: str = "T") -> str:
    lines = ["| Term | Value |", "|---|---|"]
    lines += [f"| {tag}{i} | {'x' * 40} |" for i in range(rows)]
    return "\n".join(lines)


# --- estimate_tokens ----------------------------------------------------------------------------


def test_estimate_tokens() -> None:
    est = rag_module("chunking").estimate_tokens
    assert est("") == 0
    assert est("a") == 1
    assert est("abc") == 1
    assert est("abcd") == 2
    assert est("é" * 3) == 2  # six UTF-8 bytes
    assert rag_module("chunking").MAX_CHUNK_TOKENS == 500


@given(st.text(max_size=300))
def test_estimate_tokens_formula(s: str) -> None:
    assert rag_module("chunking").estimate_tokens(s) == math.ceil(len(s.encode("utf-8")) / 3)


# --- context header -----------------------------------------------------------------------------


def test_context_header_open_ended() -> None:
    h = rag_module("chunking").context_header(make_doc("x"), (TITLE, "DAP (Delivered At Place)"))
    assert h == (
        "Document: Test Doc (test-doc v1)\n"
        "Section: Test Doc > DAP (Delivered At Place)\n"
        "Effective: from 2026-01-01 until further notice"
    )


def test_context_header_with_end_date() -> None:
    doc = make_doc("x", effective_to=datetime(2026, 10, 1, tzinfo=UTC))
    h = rag_module("chunking").context_header(doc, (TITLE,))
    assert h.splitlines() == [
        "Document: Test Doc (test-doc v1)",
        "Section: Test Doc",
        "Effective: from 2026-01-01 to 2026-10-01",
    ]


# --- sections -----------------------------------------------------------------------------------


def test_intro_and_h2_sections() -> None:
    out = chunks("# Test Doc\n\nIntro text.\n\n## Alpha\n\nAlpha body.\n\n## Beta\n\nBeta body.\n")
    assert [c.section_path for c in out] == [(TITLE,), (TITLE, "Alpha"), (TITLE, "Beta")]
    assert [c.heading for c in out] == [TITLE, "Alpha", "Beta"]
    assert [c.text for c in out] == ["Intro text.", "Alpha body.", "Beta body."]
    assert [c.ordinal for c in out] == [0, 1, 2]
    assert [c.chunk_id for c in out] == ["test-doc:v1:000", "test-doc:v1:001", "test-doc:v1:002"]
    assert all(c.doc_id == "test-doc" and c.version == "v1" for c in out)


def test_content_header_hashes_and_tokens() -> None:
    mod = rag_module("chunking")
    doc = make_doc("# Test Doc\n\n## Alpha\n\nAlpha body.\n")
    [c] = mod.chunk_document(doc)
    assert c.context_header == mod.context_header(doc, (TITLE, "Alpha"))
    assert c.content == c.context_header + "\n\n" + c.text
    assert c.token_estimate == mod.estimate_tokens(c.content)
    assert c.content_sha256 == hashlib.sha256(c.content.encode("utf-8")).hexdigest()
    assert "## Alpha" not in c.text


def test_empty_intro_gives_no_chunk_and_ordinals_start_at_zero() -> None:
    out = chunks("# Test Doc\n\n## Alpha\n\nAlpha body.\n")
    assert [(c.ordinal, c.section_path) for c in out] == [(0, (TITLE, "Alpha"))]


def test_heading_with_empty_body_gives_no_chunk() -> None:
    out = chunks("# Test Doc\n\n## Empty\n\n## Full\n\nBody.\n\n## Also empty\n")
    assert [c.section_path for c in out] == [(TITLE, "Full")]
    assert [c.ordinal for c in out] == [0]


def test_h3_starts_its_own_section() -> None:
    body = (
        "# Test Doc\n\n## Parent\n\nParent own text.\n\n### Child A\n\nA text.\n\n"
        "### Child B\n\nB text.\n\n## Next\n\nNext text.\n"
    )
    out = chunks(body)
    assert [c.section_path for c in out] == [
        (TITLE, "Parent"),
        (TITLE, "Parent", "Child A"),
        (TITLE, "Parent", "Child B"),
        (TITLE, "Next"),
    ]
    assert [c.heading for c in out] == ["Parent", "Child A", "Child B", "Next"]
    assert out[1].context_header.splitlines()[1] == "Section: Test Doc > Parent > Child A"


def test_h2_without_own_text_but_with_h3_gives_only_the_h3_chunks() -> None:
    out = chunks("# Test Doc\n\n## Parent\n\n### Child\n\nChild text.\n")
    assert [c.section_path for c in out] == [(TITLE, "Parent", "Child")]


def test_hash_inside_a_fenced_code_block_is_not_a_heading() -> None:
    body = "# Test Doc\n\n## Alpha\n\nBefore.\n\n```\n# not a heading\n## nor this\n```\n\nAfter.\n"
    [c] = chunks(body)
    assert c.section_path == (TITLE, "Alpha")
    assert "# not a heading" in c.text
    assert "## nor this" in c.text
    assert "After." in c.text


def test_table_stays_whole_in_its_section() -> None:
    rows = table(6)
    out = chunks(f"# Test Doc\n\n## Terms\n\nLead-in.\n\n{rows}\n\nAfter the table.\n")
    [c] = out
    for line in rows.splitlines():
        assert line in c.text.splitlines()


def test_text_is_stripped_markdown_source() -> None:
    [c] = chunks("# Test Doc\n\n## A\n\n\n  Some **bold** text\n\n- item 1\n- item 2\n\n\n")
    assert c.text == c.text.strip()
    assert "**bold**" in c.text
    assert "- item 2" in c.text


def test_deterministic() -> None:
    body = "# Test Doc\n\nIntro.\n\n## A\n\nText a.\n\n## B\n\nText b.\n"
    assert chunks(body) == chunks(body)


def test_chunk_is_frozen() -> None:
    [c] = chunks("# Test Doc\n\n## A\n\nText.\n")
    with pytest.raises(AttributeError):
        c.text = "x"


# --- size limit ---------------------------------------------------------------------------------


def test_section_under_the_limit_is_not_split() -> None:
    body = "# Test Doc\n\n## A\n\n" + "\n\n".join(para(f"p{i}_", 300) for i in range(4)) + "\n"
    out = chunks(body)  # about 1200 bytes of text, 400 tokens with the header
    assert len(out) == 1
    assert out[0].token_estimate <= rag_module("chunking").MAX_CHUNK_TOKENS


def test_oversized_section_is_split_at_block_boundaries_with_one_block_overlap() -> None:
    mod = rag_module("chunking")
    paras = [para(f"q{i}_", 400) for i in range(12)]
    out = chunks("# Test Doc\n\n## Big\n\n" + "\n\n".join(paras) + "\n")
    assert len(out) >= 3
    assert [c.ordinal for c in out] == list(range(len(out)))
    assert len({c.chunk_id for c in out}) == len(out)
    assert len({c.section_path for c in out}) == 1
    assert len({c.context_header for c in out}) == 1
    assert out[0].section_path == (TITLE, "Big")
    for c in out:
        assert c.token_estimate <= mod.MAX_CHUNK_TOKENS
        assert c.content == c.context_header + "\n\n" + c.text
        # paragraphs are never cut
        assert all(p in paras for p in c.text.split("\n\n"))
    for prev, nxt in itertools.pairwise(out):
        prev_blocks, next_blocks = prev.text.split("\n\n"), nxt.text.split("\n\n")
        assert next_blocks[0] == prev_blocks[-1]  # overlap: exactly the last block
        assert next_blocks[1] not in prev_blocks  # ... and only that one
    covered = {p for c in out for p in c.text.split("\n\n")}
    assert covered == set(paras)


def test_no_overlap_when_the_last_block_of_a_part_is_a_table() -> None:
    big_table = table(8, "OVL")  # about 480 bytes
    pa, pb = para("pa_", 700), para("pb_", 700)
    out = chunks(f"# Test Doc\n\n## Big\n\n{big_table}\n\n{pa}\n\n{pb}\n")
    assert len(out) == 2
    assert out[0].text == big_table
    assert out[1].text == f"{pa}\n\n{pb}"


def test_single_block_larger_than_the_limit_stays_whole() -> None:
    huge = para("h_", 4000)
    out = chunks(f"# Test Doc\n\n## Big\n\n{huge}\n")
    assert len(out) == 1
    assert out[0].text == huge
    assert out[0].token_estimate > rag_module("chunking").MAX_CHUNK_TOKENS


def test_table_larger_than_the_limit_is_never_cut() -> None:
    big_table = table(60)
    out = chunks(f"# Test Doc\n\n## Big\n\n{big_table}\n")
    assert [c.text for c in out] == [big_table]


# --- property: nothing of the body is lost ------------------------------------------------------

_WORDS = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=9)
_LINE = st.lists(_WORDS, min_size=1, max_size=40).map(" ".join)
_SECTION = st.tuples(
    st.lists(_WORDS, min_size=1, max_size=3).map(" ".join),
    st.lists(_LINE, min_size=0, max_size=14),
    st.sampled_from([2, 2, 2, 3]),
)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(intro=st.lists(_LINE, max_size=3), sections=st.lists(_SECTION, min_size=1, max_size=6))
def test_every_body_line_is_in_some_chunk(
    intro: list[str], sections: list[tuple[str, list[str], int]]
) -> None:
    parts = [f"# {TITLE}", ""]
    for line in intro:
        parts += [line, ""]
    # an h3 needs an h2 before it
    seen_h2 = False
    source_lines = [*intro]
    for title, lines, level in sections:
        if level == 3 and not seen_h2:
            level = 2
        seen_h2 = seen_h2 or level == 2
        parts += [f"{'#' * level} {title}", ""]
        for line in lines:
            parts += [line, ""]
        source_lines += lines
    out = chunks("\n".join(parts) + "\n")
    texts = "\n".join(c.text for c in out)
    for line in source_lines:
        if line.strip():
            assert line in texts
    assert [c.ordinal for c in out] == list(range(len(out)))
    assert len({c.chunk_id for c in out}) == len(out)
    assert all(re.fullmatch(r"test-doc:v1:\d{3}", c.chunk_id) for c in out)
    assert out == chunks("\n".join(parts) + "\n")  # deterministic
