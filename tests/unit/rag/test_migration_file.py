"""Migration 0004 (kb tables) exists and chains onto 0003 (`alembic check` runs in make check)."""

from __future__ import annotations

from fakes.embedder import REPO_ROOT

PATH = REPO_ROOT / "migrations" / "versions" / "20261217_0004_kb.py"


def test_migration_file_chains_onto_0003() -> None:
    assert PATH.is_file(), f"missing {PATH.name}"
    src = PATH.read_text(encoding="utf-8")
    assert 'revision: str = "0004"' in src
    assert '"0003"' in src
    for needle in ("kb_documents", "kb_chunks", "hnsw", "vector_cosine_ops", "gin"):
        assert needle in src, needle
