"""The committed KB cache (`evals/kb/cache/`, M4.4): size, metadata, and coverage.

Owner decisions: "A test fails if the cache passes 4 MB." and "a miss is a failure, never a
skip": a KB edit or a new question without `make kb-cache` fails here with a message that names
the chunk and the command, instead of failing later in the replay.
"""

from __future__ import annotations

import json
from typing import Any

from fakes.kb_cache import (
    CACHE_DIR,
    MAX_CACHE_BYTES,
    corpus_chunks,
    kb_module,
    load_questions,
)


def cache() -> Any:
    return kb_module("cache").KbCache.load(CACHE_DIR)


def test_the_size_limit_constant_is_4_mib() -> None:
    assert kb_module("cache").MAX_CACHE_BYTES == MAX_CACHE_BYTES == 4 * 1024 * 1024


def test_cache_stays_within_4_mib() -> None:
    size = cache().size_bytes(CACHE_DIR)
    assert size <= MAX_CACHE_BYTES, f"cache is {size} bytes, limit {MAX_CACHE_BYTES}"
    assert size == sum(p.stat().st_size for p in CACHE_DIR.iterdir() if p.is_file())


def test_meta_json_keys_and_models() -> None:
    meta: dict[str, Any] = json.loads((CACHE_DIR / "meta.json").read_text("utf-8"))
    for key in (
        "embedding_model", "embedding_revision", "rerank_model", "rerank_revision",
        "tei_image", "tei_flags", "built_at", "embedding_dim", "counts",
    ):  # fmt: skip
        assert key in meta, key
    assert meta["embedding_model"] == "BAAI/bge-m3"
    assert meta["rerank_model"] == "BAAI/bge-reranker-v2-m3"
    assert meta["embedding_dim"] == 1024
    assert meta["embedding_revision"]
    assert meta["rerank_revision"]
    assert "tokens_measured" in json.dumps(meta)  # real TEI token counts, for the report


def test_every_chunk_of_the_corpus_has_an_embedding() -> None:
    kc = cache()
    missing: list[str] = []
    for chunk in corpus_chunks():  # published and superseded: both are ingested
        try:
            kc.get_embedding(chunk.content)
        except kb_module("cache").CacheMiss:
            missing.append(chunk.chunk_id)
    assert not missing, (
        f"{len(missing)} chunk(s) of kb/ have no embedding in evals/kb/cache "
        f"(first: {missing[:5]}); the KB changed: run `make kb-cache` and commit the cache"
    )


def test_every_question_of_both_splits_has_an_embedding() -> None:
    kc = cache()
    missing: list[str] = []
    for split in ("dev", "test"):
        for q in load_questions(split):
            try:
                kc.get_embedding(q["question"])
            except kb_module("cache").CacheMiss:
                missing.append(q["id"])
    assert not missing, f"no embedding for question(s) {missing[:10]}: run `make kb-cache`"


def test_the_five_scenario_queries_have_embeddings() -> None:
    queries = kb_module("scenarios").SCENARIO_QUERIES
    assert len(queries) == 5
    kc = cache()
    for name, text in queries.items():
        kc.get_embedding(text)
        assert name


def test_the_cache_holds_at_least_one_rerank_score_per_question() -> None:
    kc = cache()
    n_questions = len(load_questions("dev")) + len(load_questions("test"))
    assert kc.n_embeddings >= len(corpus_chunks()) + n_questions
    assert kc.n_rerank >= n_questions  # at least one scored candidate each (20 each in fact)
