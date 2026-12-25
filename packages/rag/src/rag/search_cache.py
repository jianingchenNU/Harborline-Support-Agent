"""The stored search (M4.4): real embeddings and reranker scores, replayed without TEI.

Owner decision: "No TEI in CI ...; eval replay from a committed embedding cache keyed by
model + text hash; a miss is a failure, never a skip." A miss raises `CacheMiss`, which is
deliberately NOT an `EmbedderUnavailable` / `RerankerUnavailable`: `rag.retrieval.search` turns
those into a typed `unavailable` result, and a hole in the cache must fail an eval instead.
The public demo has no search models (M9.1) and wants exactly that result: `StoredEmbedder` and
`StoredReranker`.

Files of a cache directory (little-endian, no header, deterministic bytes):

- `embeddings.idx`: the 32-byte SHA-256 digests of the embedding keys, ascending;
- `embeddings.bin`: one vector of `EMBEDDING_DIM` float32 per digest, in the same order;
- `rerank.bin`: records of 32-byte digest + one float32 score, ascending by digest;
- `meta.json`: models, revisions, counts, TEI image and flags, measured tokens, `built_at`.

Keys: `sha256(model \\n revision \\n text)` and `sha256(model \\n revision \\n query \\n NUL \\n
text)`; the texts themselves are never stored.
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rag.embedding import EMBEDDING_DIM, Embedder, EmbedderUnavailable
from rag.rerank import Reranker, RerankerUnavailable

MAX_CACHE_BYTES = 4 * 1024 * 1024  # owner decision: "A test fails if the cache passes 4 MB."

DIGEST_BYTES = 32
VECTOR_BYTES = EMBEDDING_DIM * 4
RERANK_RECORD_BYTES = DIGEST_BYTES + 4
EMBEDDINGS_IDX = "embeddings.idx"
EMBEDDINGS_BIN = "embeddings.bin"
RERANK_BIN = "rerank.bin"
META_JSON = "meta.json"
_VECTOR = struct.Struct(f"<{EMBEDDING_DIM}f")
_SCORE = struct.Struct("<f")
_PREVIEW_CHARS = 80


class CacheMiss(Exception):
    """A text (or a query/text pair) is not in the cache: run `make kb-cache`."""


def _digest(parts: Sequence[str]) -> bytes:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).digest()


def embedding_key(model: str, revision: str, text: str) -> str:
    return _digest((model, revision, text)).hex()


def rerank_key(model: str, revision: str, query: str, text: str) -> str:
    return _digest((model, revision, query, "\x00", text)).hex()


def _write_if_changed(path: Path, data: bytes) -> None:
    """Atomic (temporary file + rename); an unchanged file is not rewritten."""
    if path.is_file() and path.stat().st_size == len(data) and path.read_bytes() == data:
        return
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)


class KbCache:
    """In-memory cache with a deterministic on-disk form. The model and revision attributes
    are part of every key and may be set (the builder reads them from TEI `/info`)."""

    def __init__(
        self,
        embedding_model: str,
        embedding_revision: str,
        rerank_model: str,
        rerank_revision: str,
    ) -> None:
        self.embedding_model = embedding_model
        self.embedding_revision = embedding_revision
        self.rerank_model = rerank_model
        self.rerank_revision = rerank_revision
        self.tei_image: dict[str, Any] = {}
        self.tei_flags: dict[str, Any] = {}
        self.tokens_measured: int | None = None
        self.built_at: str | None = None
        self._embeddings: dict[bytes, bytes] = {}
        self._rerank: dict[bytes, bytes] = {}

    @classmethod
    def empty(
        cls, embedding_model: str, embedding_revision: str, rerank_model: str, rerank_revision: str
    ) -> KbCache:
        return cls(embedding_model, embedding_revision, rerank_model, rerank_revision)

    # --- lookups ---------------------------------------------------------------------------

    def _embedding_digest(self, text: str) -> bytes:
        return _digest((self.embedding_model, self.embedding_revision, text))

    def _rerank_digest(self, query: str, text: str) -> bytes:
        return _digest((self.rerank_model, self.rerank_revision, query, "\x00", text))

    @property
    def n_embeddings(self) -> int:
        return len(self._embeddings)

    @property
    def n_rerank(self) -> int:
        return len(self._rerank)

    def has_embedding(self, text: str) -> bool:
        return self._embedding_digest(text) in self._embeddings

    def has_rerank(self, query: str, text: str) -> bool:
        return self._rerank_digest(query, text) in self._rerank

    def put_embedding(self, text: str, vector: Sequence[float]) -> None:
        if len(vector) != EMBEDDING_DIM:
            raise ValueError(f"an embedding has {len(vector)} components, not {EMBEDDING_DIM}")
        self._embeddings[self._embedding_digest(text)] = _VECTOR.pack(*vector)

    def put_rerank(self, query: str, text: str, score: float) -> None:
        self._rerank[self._rerank_digest(query, text)] = _SCORE.pack(score)

    def prune_rerank(self, keep: Iterable[tuple[str, str]]) -> int:
        """Drop every rerank score whose (query, text) pair is not in `keep`; the number
        dropped. Scores of pairs no current question needs (an edited section, a removed
        question, another reranker input) do not stay in the committed cache."""
        wanted = {self._rerank_digest(query, text) for query, text in keep}
        stale = [digest for digest in self._rerank if digest not in wanted]
        for digest in stale:
            del self._rerank[digest]
        return len(stale)

    def get_embedding(self, text: str) -> list[float]:
        raw = self._embeddings.get(self._embedding_digest(text))
        if raw is None:
            raise CacheMiss(
                f"no embedding in the KB cache for {self.embedding_model}@"
                f"{self.embedding_revision}: {text[:_PREVIEW_CHARS]!r} (run `make kb-cache`)"
            )
        return list(_VECTOR.unpack(raw))

    def get_rerank(self, query: str, text: str) -> float:
        raw = self._rerank.get(self._rerank_digest(query, text))
        if raw is None:
            raise CacheMiss(
                f"no rerank score in the KB cache for {self.rerank_model}@{self.rerank_revision}:"
                f" query {query[:_PREVIEW_CHARS]!r}, text {text[:_PREVIEW_CHARS]!r}"
                " (run `make kb-cache`)"
            )
        return float(_SCORE.unpack(raw)[0])

    # --- files -----------------------------------------------------------------------------

    def meta(self) -> dict[str, Any]:
        return {
            "embedding_model": self.embedding_model,
            "embedding_revision": self.embedding_revision,
            "rerank_model": self.rerank_model,
            "rerank_revision": self.rerank_revision,
            "embedding_dim": EMBEDDING_DIM,
            "counts": {"embeddings": self.n_embeddings, "rerank": self.n_rerank},
            "tokens_measured": self.tokens_measured,
            "tei_image": self.tei_image,
            "tei_flags": self.tei_flags,
            "built_at": self.built_at
            or datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        }

    def save(self, directory: Path) -> None:
        """Each file is replaced atomically; files whose bytes did not change are left alone
        (the builder saves after every question, and only `rerank.bin` grows then)."""
        directory.mkdir(parents=True, exist_ok=True)
        digests = sorted(self._embeddings)
        _write_if_changed(
            directory / EMBEDDINGS_BIN, b"".join(self._embeddings[d] for d in digests)
        )
        _write_if_changed(directory / EMBEDDINGS_IDX, b"".join(digests))
        _write_if_changed(
            directory / RERANK_BIN, b"".join(d + self._rerank[d] for d in sorted(self._rerank))
        )
        text = json.dumps(self.meta(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        _write_if_changed(directory / META_JSON, text.encode("utf-8"))

    @classmethod
    def load(cls, directory: Path) -> KbCache:
        meta: dict[str, Any] = json.loads((directory / META_JSON).read_text("utf-8"))
        if meta.get("embedding_dim") != EMBEDDING_DIM:
            raise ValueError(f"{directory}: embedding_dim is not {EMBEDDING_DIM}")
        cache = cls(
            str(meta["embedding_model"]),
            str(meta["embedding_revision"]),
            str(meta["rerank_model"]),
            str(meta["rerank_revision"]),
        )
        cache.tei_image = dict(meta.get("tei_image") or {})
        cache.tei_flags = dict(meta.get("tei_flags") or {})
        tokens = meta.get("tokens_measured")
        cache.tokens_measured = int(tokens) if tokens is not None else None
        built_at = meta.get("built_at")
        cache.built_at = str(built_at) if built_at is not None else None

        idx = (directory / EMBEDDINGS_IDX).read_bytes()
        vectors = (directory / EMBEDDINGS_BIN).read_bytes()
        count, rest = divmod(len(idx), DIGEST_BYTES)
        if rest or len(vectors) != count * VECTOR_BYTES:
            raise ValueError(
                f"{directory}: {EMBEDDINGS_IDX} and {EMBEDDINGS_BIN} do not belong together"
                " (rebuild with `make kb-cache`)"
            )
        for i in range(count):
            cache._embeddings[idx[i * DIGEST_BYTES : (i + 1) * DIGEST_BYTES]] = vectors[
                i * VECTOR_BYTES : (i + 1) * VECTOR_BYTES
            ]
        records = (directory / RERANK_BIN).read_bytes()
        if len(records) % RERANK_RECORD_BYTES:
            raise ValueError(f"{directory}: {RERANK_BIN} is not a whole number of records")
        for start in range(0, len(records), RERANK_RECORD_BYTES):
            record = records[start : start + RERANK_RECORD_BYTES]
            cache._rerank[record[:DIGEST_BYTES]] = record[DIGEST_BYTES:]
        return cache

    @staticmethod
    def size_bytes(directory: Path) -> int:
        return sum(p.stat().st_size for p in directory.iterdir() if p.is_file())


class CachedEmbedder:
    """Serves the cache; a text that is not in it raises `CacheMiss`."""

    def __init__(self, cache: KbCache) -> None:
        self._cache = cache

    @property
    def model_id(self) -> str:
        return self._cache.embedding_model

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._cache.get_embedding(t) for t in texts]


class CachedReranker:
    """Serves the cache; a (query, text) pair that is not in it raises `CacheMiss`."""

    def __init__(self, cache: KbCache) -> None:
        self._cache = cache

    @property
    def model_id(self) -> str:
        return self._cache.rerank_model

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        return [self._cache.get_rerank(query, t) for t in texts]


class StoredEmbedder(CachedEmbedder):
    """For a service without a search model: a text that is not stored is `EmbedderUnavailable`."""

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        try:
            return await super().embed(texts)
        except CacheMiss:  # its message quotes the text
            raise EmbedderUnavailable("this search is not stored") from None


class StoredReranker(CachedReranker):
    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        try:
            return await super().rerank(query, texts)
        except CacheMiss:
            raise RerankerUnavailable("this search is not stored") from None


class RecordingEmbedder:
    """Calls the inner embedder and stores every vector it returns."""

    def __init__(self, inner: Embedder, cache: KbCache) -> None:
        self._inner = inner
        self._cache = cache

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        items = list(texts)
        vectors = await self._inner.embed(items)
        for item, vector in zip(items, vectors, strict=True):
            self._cache.put_embedding(item, vector)
        return vectors


class RecordingReranker:
    """Calls the inner reranker and stores every score it returns."""

    def __init__(self, inner: Reranker, cache: KbCache) -> None:
        self._inner = inner
        self._cache = cache

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        items = list(texts)
        scores = await self._inner.rerank(query, items)
        for item, score in zip(items, scores, strict=True):
            self._cache.put_rerank(query, item, score)
        return scores


__all__ = [
    "MAX_CACHE_BYTES",
    "CacheMiss",
    "CachedEmbedder",
    "CachedReranker",
    "KbCache",
    "RecordingEmbedder",
    "RecordingReranker",
    "StoredEmbedder",
    "StoredReranker",
    "embedding_key",
    "rerank_key",
]
