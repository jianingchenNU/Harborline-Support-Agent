"""Embedder port and the TEI client (text-embeddings-inference, `POST /embed`)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, cast

import httpx

EMBEDDING_DIM = 1024  # bge-m3 dense vectors; the width of app.kb_chunks.embedding
EMBED_BATCH_SIZE = 32  # texts per request
_TIMEOUT_SECONDS = 120.0  # CPU inference: one batch of long sections can take a while


class EmbedderUnavailable(Exception):
    """The embedder could not give a complete, well-formed result (constitution VIII)."""


class Embedder(Protocol):
    @property
    def model_id(self) -> str: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector of `EMBEDDING_DIM` floats per text, in order; all or nothing."""
        ...


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _vectors(payload: object, expected: int) -> list[list[float]]:
    if not isinstance(payload, list):
        raise EmbedderUnavailable("TEI /embed: the response is not a list of vectors")
    rows = cast("list[Any]", payload)
    if len(rows) != expected:
        raise EmbedderUnavailable(f"TEI /embed: {len(rows)} vectors for {expected} texts")
    out: list[list[float]] = []
    for row in rows:
        if not isinstance(row, list):
            raise EmbedderUnavailable("TEI /embed: a vector is not a list")
        values = cast("list[Any]", row)
        if len(values) != EMBEDDING_DIM or not all(_is_number(v) for v in values):
            raise EmbedderUnavailable(
                f"TEI /embed: a vector does not have {EMBEDDING_DIM} numeric components"
            )
        out.append([float(v) for v in values])
    return out


class TeiEmbedder:
    """Sends batches of at most `EMBED_BATCH_SIZE` texts, one request at a time. `truncate` is
    off: a text over the model's input limit is an error, never a silently shortened vector."""

    def __init__(
        self, base_url: str, model_id: str, *, client: httpx.AsyncClient | None = None
    ) -> None:
        self._url = base_url.rstrip("/") + "/embed"
        self._model_id = model_id
        self._client = client or httpx.AsyncClient(timeout=_TIMEOUT_SECONDS)

    @property
    def model_id(self) -> str:
        return self._model_id

    async def aclose(self) -> None:
        await self._client.aclose()

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        items = list(texts)
        out: list[list[float]] = []
        for start in range(0, len(items), EMBED_BATCH_SIZE):
            out.extend(await self._embed_batch(items[start : start + EMBED_BATCH_SIZE]))
        return out

    async def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        body = {"inputs": batch, "normalize": True, "truncate": False}
        try:
            response = await self._client.post(self._url, json=body)
        except httpx.HTTPError as exc:
            raise EmbedderUnavailable(f"TEI /embed: {type(exc).__name__}: {exc}") from exc
        if response.status_code != 200:
            detail = response.text[:200]
            raise EmbedderUnavailable(f"TEI /embed: HTTP {response.status_code}: {detail}")
        try:
            payload: object = response.json()
        except ValueError as exc:
            raise EmbedderUnavailable("TEI /embed: the response is not JSON") from exc
        return _vectors(payload, len(batch))


__all__ = ["EMBEDDING_DIM", "EMBED_BATCH_SIZE", "Embedder", "EmbedderUnavailable", "TeiEmbedder"]
