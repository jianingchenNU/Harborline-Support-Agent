"""rag.documents: front matter parsing and directory loading."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from fakes.embedder import KB_DIR, rag_module

KEYS = ["doc_id", "title", "version", "status", "effective_from", "effective_to", "lang", "tags"]


def front(**over: Any) -> str:
    base: dict[str, str] = {
        "doc_id": "demo-guide",
        "title": "Demo Guide",
        "version": "v1",
        "status": "published",
        "effective_from": "2026-02-01",
        "effective_to": "null",
        "lang": "en",
        "tags": "[demo, test]",
    }
    base.update({k: str(v) for k, v in over.items()})
    return "\n".join(f"{k}: {v}" for k, v in base.items() if v != "<omit>")


def doc_text(body: str = "# Demo Guide\n\n## A\n\nText.\n", **over: Any) -> str:
    return f"---\n{front(**over)}\n---\n{body}"


def test_parse_valid_document() -> None:
    text = doc_text()
    d = rag_module("documents").parse_document(text, "demo.md")
    assert (d.doc_id, d.title, d.version, d.status, d.lang) == (
        "demo-guide",
        "Demo Guide",
        "v1",
        "published",
        "en",
    )
    assert d.effective_from == datetime(2026, 2, 1, tzinfo=UTC)
    assert d.effective_from.tzinfo is not None
    assert d.effective_to is None
    assert d.tags == ("demo", "test")
    assert d.body.lstrip().startswith("# Demo Guide")
    assert "doc_id:" not in d.body
    assert d.content_sha256 == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_effective_to_is_a_utc_datetime() -> None:
    d = rag_module("documents").parse_document(
        doc_text(status="superseded", effective_to="2026-10-01"), "demo.md"
    )
    assert d.status == "superseded"
    assert d.effective_to == datetime(2026, 10, 1, tzinfo=UTC)


def test_document_is_frozen() -> None:
    d = rag_module("documents").parse_document(doc_text(), "demo.md")
    with pytest.raises(AttributeError):
        d.title = "x"  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.parametrize("key", KEYS)
def test_missing_key_is_rejected(key: str) -> None:
    mod = rag_module("documents")
    with pytest.raises(mod.KbDocumentError):
        mod.parse_document(doc_text(**{key: "<omit>"}), "demo.md")


@pytest.mark.parametrize(
    "over",
    [
        {"status": "archived"},
        {"effective_from": "soon"},
        {"effective_from": "2026-13-45"},
        {"effective_to": "next year"},
        {"effective_to": "2026-02-01"},  # equal to effective_from
        {"effective_to": "2026-01-01"},  # before effective_from
    ],
)
def test_invalid_values_are_rejected(over: dict[str, str]) -> None:
    mod = rag_module("documents")
    with pytest.raises(mod.KbDocumentError):
        mod.parse_document(doc_text(**over), "demo.md")


def test_no_front_matter_is_rejected() -> None:
    mod = rag_module("documents")
    with pytest.raises(mod.KbDocumentError):
        mod.parse_document("# Title\n\nText.\n", "demo.md")


def test_error_is_a_value_error() -> None:
    assert issubclass(rag_module("documents").KbDocumentError, ValueError)


@pytest.mark.parametrize("status", ["draft", "published", "superseded"])
def test_all_three_statuses_are_accepted(status: str) -> None:
    to = "2026-10-01" if status == "superseded" else "null"
    d = rag_module("documents").parse_document(doc_text(status=status, effective_to=to), "d.md")
    assert d.status == status


def _write(dir_: Path, name: str, **over: Any) -> None:
    (dir_ / name).write_text(doc_text(**over), encoding="utf-8")


def test_load_directory_sorted_by_file_name_and_ignores_other_files(tmp_path: Path) -> None:
    _write(tmp_path, "b-doc.md", doc_id="b-doc", title="B")
    _write(tmp_path, "a-doc.md", doc_id="a-doc", title="A")
    (tmp_path / "statements.yaml").write_text("- id: x\n", encoding="utf-8")
    (tmp_path / "glossary.yaml").write_text("terms: []\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("not a document", encoding="utf-8")
    docs = rag_module("documents").load_directory(tmp_path)
    assert [d.doc_id for d in docs] == ["a-doc", "b-doc"]


def test_same_doc_id_and_version_twice_is_rejected(tmp_path: Path) -> None:
    mod = rag_module("documents")
    _write(tmp_path, "one.md")
    _write(tmp_path, "two.md")
    with pytest.raises(mod.KbDocumentError):
        mod.load_directory(tmp_path)


def test_two_published_versions_of_one_doc_id_are_rejected(tmp_path: Path) -> None:
    mod = rag_module("documents")
    _write(tmp_path, "one.md", version="v1")
    _write(tmp_path, "two.md", version="v2")
    with pytest.raises(mod.KbDocumentError):
        mod.load_directory(tmp_path)


def test_published_and_superseded_version_of_one_doc_id_load(tmp_path: Path) -> None:
    _write(tmp_path, "one.md", version="v1", status="superseded", effective_to="2026-03-01")
    _write(tmp_path, "two.md", version="v2", effective_from="2026-03-01")
    assert len(rag_module("documents").load_directory(tmp_path)) == 2


def test_real_corpus_loads() -> None:
    docs = rag_module("documents").load_directory(KB_DIR)
    names = sorted(p.name for p in KB_DIR.glob("*.md"))
    assert len(docs) == len(names) == 14
    assert sum(d.status == "published" for d in docs) == 13
    superseded = [d for d in docs if d.status == "superseded"]
    assert [(d.doc_id, d.version) for d in superseded] == [("claims-returns-policy", "v4")]
    assert superseded[0].effective_to == datetime(2026, 10, 1, tzinfo=UTC)
    assert all(d.effective_from.tzinfo is not None for d in docs)
    # sorted by file name: claims-returns-policy.md (v5) comes before ...v4.md
    ids = [(d.doc_id, d.version) for d in docs if d.doc_id == "claims-returns-policy"]
    assert ids == [("claims-returns-policy", "v5"), ("claims-returns-policy", "v4")]
