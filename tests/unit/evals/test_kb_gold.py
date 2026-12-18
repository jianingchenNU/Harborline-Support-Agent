"""Gold mapping of the KB question set (M4.4): `evals.kb.metrics.gold_chunk_ids`.

A gold entry `{doc_id, section}` names a section of a published document; it maps to that
document's chunk whose `section_path[1:]` joined by " > " equals the section, and
"(introduction)" maps to the chunk whose section_path is just the title. `chunks` is the list
of chunks of the PUBLISHED documents (a superseded version never is gold).
The test split is only loaded programmatically here: counts and resolution, no question text.
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes.kb_cache import corpus_chunks, kb_module, load_questions


def gold_ids(gold: list[dict[str, str]], chunks: list[Any]) -> frozenset[str]:
    return kb_module("metrics").gold_chunk_ids(gold, chunks)


@pytest.fixture(scope="module")
def chunks() -> list[Any]:
    return corpus_chunks(published_only=True)


def test_a_named_section_maps_to_its_chunk(chunks: list[Any]) -> None:
    c = next(x for x in chunks if len(x.section_path) >= 2)
    section = " > ".join(c.section_path[1:])
    assert gold_ids([{"doc_id": c.doc_id, "section": section}], chunks) == {c.chunk_id}


def test_introduction_maps_to_the_title_chunk(chunks: list[Any]) -> None:
    c = next(x for x in chunks if len(x.section_path) == 1)
    assert gold_ids([{"doc_id": c.doc_id, "section": "(introduction)"}], chunks) == {c.chunk_id}


def test_several_entries_give_the_union(chunks: list[Any]) -> None:
    a, b = [x for x in chunks if len(x.section_path) >= 2][:2]
    got = gold_ids(
        [
            {"doc_id": a.doc_id, "section": " > ".join(a.section_path[1:])},
            {"doc_id": b.doc_id, "section": " > ".join(b.section_path[1:])},
        ],
        chunks,
    )
    assert got == {a.chunk_id, b.chunk_id}


@pytest.mark.parametrize(
    "gold",
    [
        [{"doc_id": "no-such-document", "section": "(introduction)"}],
        [{"doc_id": "faq-general", "section": "A section that does not exist"}],
    ],
)
def test_unknown_doc_or_section_raises(chunks: list[Any], gold: list[dict[str, str]]) -> None:
    with pytest.raises(ValueError, match=r".*"):
        gold_ids(gold, chunks)


@pytest.mark.parametrize("split", ["dev", "test"])
def test_every_gold_entry_resolves_on_the_real_corpus(chunks: list[Any], split: str) -> None:
    published = {c.chunk_id for c in chunks}
    for q in load_questions(split):
        got = gold_ids(q["gold"], chunks)
        assert got <= published
        if q["answerable"]:
            assert len(got) >= 1, q["id"]
        else:
            assert got == frozenset(), q["id"]
            assert q["gold"] == []


@pytest.mark.parametrize("split", ["dev", "test"])
def test_no_gold_chunk_is_superseded(split: str) -> None:
    published = {c.chunk_id for c in corpus_chunks(published_only=True)}
    for q in load_questions(split):
        for c in gold_ids(q["gold"], corpus_chunks(published_only=True)):
            assert c in published
            assert not c.startswith("claims-returns-policy:v4:")
