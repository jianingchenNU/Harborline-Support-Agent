"""`evals.kb.cache` (M4.4): the committed embedding / rerank cache, its keys, its exact round
trip, deterministic bytes, and the wrappers that serve it.

Owner decision: "No TEI in CI (deterministic fake embedder in unit tests; eval replay from a
committed embedding cache keyed by model + text hash; a miss is a failure, never a skip)."
A miss must fail the run loudly: `CacheMiss` is NOT an `EmbedderUnavailable` /
`RerankerUnavailable`, because `search` turns those into a typed `unavailable` result and an
outage must never be counted as an abstention.
"""

from __future__ import annotations

import hashlib
import random
import struct
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.embedder import EMBEDDING_DIM, FakeEmbedder, rag_module
from fakes.kb_cache import kb_module
from fakes.reranker import FakeReranker

EM, ER, RM, RR = "BAAI/bge-m3", "rev-e", "BAAI/bge-reranker-v2-m3", "rev-r"


def c() -> Any:
    return kb_module("cache")


def new_cache() -> Any:
    return c().KbCache.empty(EM, ER, RM, RR)


def f32(x: float) -> float:
    return struct.unpack("<f", struct.pack("<f", x))[0]


def vec(seed: float, dim: int = EMBEDDING_DIM) -> list[float]:
    return [f32(((i * 7 + seed) % 13 - 6) / 7.0) for i in range(dim)]


# --- keys -----------------------------------------------------------------------------------


def test_embedding_key_is_sha256_of_model_revision_text() -> None:
    want = hashlib.sha256(b"BAAI/bge-m3\nrev\nhello \xc3\xa4").hexdigest()
    assert c().embedding_key("BAAI/bge-m3", "rev", "hello ä") == want


def test_rerank_key_is_sha256_with_the_separator() -> None:
    want = hashlib.sha256(b"M\nR\nthe query\n\x00\nthe text").hexdigest()
    assert c().rerank_key("M", "R", "the query", "the text") == want


def test_rerank_key_cannot_confuse_query_and_text_boundaries() -> None:
    assert c().rerank_key("M", "R", "ab", "c") != c().rerank_key("M", "R", "a", "bc")
    assert c().rerank_key("M", "R", "a", "b") != c().rerank_key("M", "R", "b", "a")


def test_embedding_and_rerank_stores_do_not_answer_each_other() -> None:
    # the key formulas make rerank_key(a, b) equal embedding_key("a\n\x00\nb"); the stores are
    # separate, so neither may serve the other
    only_embedding = new_cache()
    only_embedding.put_embedding("a\n\x00\nb", vec(1))
    with pytest.raises(c().CacheMiss):
        only_embedding.get_rerank("a", "b")
    only_rerank = new_cache()
    only_rerank.put_rerank("a", "b", 0.5)
    with pytest.raises(c().CacheMiss):
        only_rerank.get_embedding("a\n\x00\nb")


@given(st.text(max_size=20), st.text(max_size=20), st.text(max_size=30), st.text(max_size=30))
@settings(max_examples=100, deadline=None)
def test_keys_depend_on_every_part(model: str, rev: str, a: str, b: str) -> None:
    k = c().embedding_key(model, rev, a)
    assert len(k) == 64
    assert k == c().embedding_key(model, rev, a)
    assert k != c().embedding_key(model + "x", rev, a)
    assert k != c().embedding_key(model, rev + "x", a)
    assert k != c().embedding_key(model, rev, a + "x")
    assert c().rerank_key(model, rev, a, b) != c().rerank_key(model, rev, a, b + "x")


# --- CacheMiss ------------------------------------------------------------------------------


def test_cache_miss_is_not_an_unavailable_error() -> None:
    miss = c().CacheMiss
    assert issubclass(miss, Exception)
    assert not issubclass(miss, rag_module("embedding").EmbedderUnavailable)
    assert not issubclass(miss, rag_module("rerank").RerankerUnavailable)


def test_miss_message_names_the_kind_and_the_first_80_characters() -> None:
    cache = new_cache()
    text = "A" * 80 + "TAILMARK"
    with pytest.raises(c().CacheMiss) as e1:
        cache.get_embedding(text)
    assert "embedding" in str(e1.value)
    assert "A" * 80 in str(e1.value)
    assert "TAILMARK" not in str(e1.value)
    with pytest.raises(c().CacheMiss) as e2:
        cache.get_rerank("q", text)
    assert "rerank" in str(e2.value)
    assert "A" * 80 in str(e2.value)
    assert "TAILMARK" not in str(e2.value)


# --- store, round trip, determinism ---------------------------------------------------------


def test_put_get_and_counters() -> None:
    cache = new_cache()
    assert (cache.n_embeddings, cache.n_rerank) == (0, 0)
    cache.put_embedding("t1", vec(1))
    cache.put_embedding("t2", vec(2))
    cache.put_rerank("q", "t1", 0.25)
    assert (cache.n_embeddings, cache.n_rerank) == (2, 1)
    assert cache.get_embedding("t1") == vec(1)
    assert cache.get_rerank("q", "t1") == pytest.approx(0.25)
    with pytest.raises(c().CacheMiss):
        cache.get_rerank("other query", "t1")
    with pytest.raises(c().CacheMiss):
        cache.get_embedding("t3")


def test_putting_the_same_key_twice_keeps_one_entry() -> None:
    cache = new_cache()
    cache.put_embedding("t", vec(1))
    cache.put_embedding("t", vec(1))
    assert cache.n_embeddings == 1


def test_save_load_round_trip_is_exact_to_float32(tmp_path: Path) -> None:
    cache = new_cache()
    texts = [f"text {i}" for i in range(5)]
    for i, t in enumerate(texts):
        cache.put_embedding(t, vec(float(i)))
        cache.put_rerank("query", t, f32(0.1 * i + 0.013))
    cache.save(tmp_path)
    back = c().KbCache.load(tmp_path)
    assert (back.n_embeddings, back.n_rerank) == (5, 5)
    for i, t in enumerate(texts):
        got = back.get_embedding(t)
        assert len(got) == EMBEDDING_DIM
        assert [struct.pack("<f", x) for x in got] == [struct.pack("<f", x) for x in vec(float(i))]
        assert abs(back.get_rerank("query", t) - f32(0.1 * i + 0.013)) <= 1e-6
    assert back.embedding_model == EM
    assert back.rerank_model == RM


@given(
    seed=st.integers(min_value=0, max_value=2**32 - 1),
    s=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, width=32),
)
@settings(max_examples=15, deadline=None)
def test_any_float32_vector_and_score_round_trip(
    seed: int, s: float, tmp_path_factory: pytest.TempPathFactory
) -> None:
    rng = random.Random(seed)  # noqa: S311  (test data, not cryptography)
    v = [f32(rng.uniform(-1.0, 1.0)) for _ in range(EMBEDDING_DIM)]
    d = tmp_path_factory.mktemp("kbc")
    cache = new_cache()
    cache.put_embedding("x", v)
    cache.put_rerank("q", "x", s)
    cache.save(d)
    back = c().KbCache.load(d)
    assert [struct.pack("<f", a) for a in back.get_embedding("x")] == [
        struct.pack("<f", a) for a in v
    ]
    assert abs(back.get_rerank("q", "x") - s) <= 1e-6 * max(1.0, abs(s))


def test_save_is_deterministic_and_independent_of_insertion_order(tmp_path: Path) -> None:
    items = [(f"text {i}", vec(float(i))) for i in range(6)]
    a, b = new_cache(), new_cache()
    for t, v in items:
        a.put_embedding(t, v)
        a.put_rerank("q", t, f32(0.5 + len(t)))
    for t, v in reversed(items):
        b.put_embedding(t, v)
        b.put_rerank("q", t, f32(0.5 + len(t)))
    da, db = tmp_path / "a", tmp_path / "b"
    a.save(da)
    b.save(db)
    files_a = sorted(p.name for p in da.iterdir())
    assert files_a == sorted(p.name for p in db.iterdir())
    assert {"embeddings.bin", "embeddings.idx", "rerank.bin", "meta.json"} <= set(files_a)
    for name in files_a:
        if name == "meta.json":
            continue  # `built_at` is allowed to differ
        assert (da / name).read_bytes() == (db / name).read_bytes(), name


def test_size_bytes_is_the_sum_of_the_files(tmp_path: Path) -> None:
    cache = new_cache()
    for i in range(3):
        cache.put_embedding(f"t{i}", vec(float(i)))
        cache.put_rerank("q", f"t{i}", 0.5)
    cache.save(tmp_path)
    assert cache.size_bytes(tmp_path) == sum(p.stat().st_size for p in tmp_path.iterdir())
    assert cache.size_bytes(tmp_path) >= 3 * EMBEDDING_DIM * 4


def test_meta_json_records_the_models_and_counts(tmp_path: Path) -> None:
    import json

    cache = new_cache()
    cache.put_embedding("t", vec(1))
    cache.save(tmp_path)
    meta = json.loads((tmp_path / "meta.json").read_text("utf-8"))
    assert meta["embedding_model"] == EM
    assert meta["embedding_revision"] == ER
    assert meta["rerank_model"] == RM
    assert meta["rerank_revision"] == RR
    assert meta["embedding_dim"] == 1024


def test_load_of_a_missing_directory_fails(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        c().KbCache.load(tmp_path / "nope")


def test_a_different_revision_is_a_miss() -> None:
    cache = new_cache()
    cache.put_embedding("t", vec(1))
    cache.put_rerank("q", "t", 0.5)
    other = c().KbCache.empty(EM, "another-revision", RM, "another-revision")
    with pytest.raises(c().CacheMiss):
        other.get_embedding("t")
    with pytest.raises(c().CacheMiss):
        other.get_rerank("q", "t")


# --- cached and recording wrappers ----------------------------------------------------------


async def test_cached_embedder_serves_the_cache_and_misses_loudly() -> None:
    cache = new_cache()
    cache.put_embedding("a", vec(1))
    cache.put_embedding("b", vec(2))
    emb = c().CachedEmbedder(cache)
    assert emb.model_id == EM
    assert await emb.embed(["b", "a"]) == [vec(2), vec(1)]
    assert await emb.embed([]) == []
    with pytest.raises(c().CacheMiss):
        await emb.embed(["a", "missing"])


async def test_cached_reranker_serves_the_cache_and_misses_loudly() -> None:
    cache = new_cache()
    cache.put_rerank("q", "t1", 0.5)
    cache.put_rerank("q", "t2", f32(0.75))
    rr = c().CachedReranker(cache)
    assert rr.model_id == RM
    assert await rr.rerank("q", ["t2", "t1"]) == [pytest.approx(0.75), pytest.approx(0.5)]
    with pytest.raises(c().CacheMiss):
        await rr.rerank("q", ["t1", "t9"])
    with pytest.raises(c().CacheMiss):
        await rr.rerank("another query", ["t1"])


async def test_a_miss_is_not_swallowed_by_search_into_a_typed_result() -> None:
    """`CacheMiss` must propagate out of the wrapper; `search` only catches the *Unavailable
    classes (checked here on the class hierarchy and on the raised type)."""
    emb = c().CachedEmbedder(new_cache())
    with pytest.raises(c().CacheMiss) as info:
        await emb.embed(["x"])
    assert not isinstance(info.value, rag_module("embedding").EmbedderUnavailable)


async def test_recording_embedder_stores_what_the_inner_returns() -> None:
    cache = new_cache()
    inner = FakeEmbedder(EM)
    rec = c().RecordingEmbedder(inner, cache)
    out = await rec.embed(["alpha", "beta"])
    assert out == await inner.embed(["alpha", "beta"])
    assert cache.n_embeddings == 2
    for t, v in zip(("alpha", "beta"), out, strict=True):
        assert cache.get_embedding(t) == pytest.approx(v, abs=1e-6)
    assert rec.model_id == EM


async def test_recording_reranker_stores_what_the_inner_returns() -> None:
    cache = new_cache()
    inner = FakeReranker(RM)
    rec = c().RecordingReranker(inner, cache)
    out = await rec.rerank("lantern procedure", ["lantern text", "other"])
    assert cache.n_rerank == 2
    assert cache.get_rerank("lantern procedure", "lantern text") == pytest.approx(out[0])
    assert cache.get_rerank("lantern procedure", "other") == pytest.approx(out[1])
    # what was recorded can then be replayed offline
    replay = await c().CachedReranker(cache).rerank("lantern procedure", ["other", "lantern text"])
    assert replay == [pytest.approx(out[1]), pytest.approx(out[0])]
