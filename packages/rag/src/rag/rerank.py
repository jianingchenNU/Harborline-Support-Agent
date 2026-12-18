"""Reranker port and the TEI client (text-embeddings-inference, `POST /rerank`)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, cast

import httpx

RERANK_BATCH_SIZE = 32  # texts per request
_TIMEOUT_SECONDS = 60.0  # CPU inference: about 0.4 s per (query, text) pair


class RerankerUnavailable(Exception):
    """The reranker could not give a complete, well-formed result (constitution VIII)."""


class Reranker(Protocol):
    @property
    def model_id(self) -> str: ...

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        """One relevance score in [0, 1] per text, in input order; all or nothing."""
        ...


def _scores(payload: object, expected: int) -> list[float]:
    if not isinstance(payload, list):
        raise RerankerUnavailable("TEI /rerank: the response is not a list")
    rows = cast("list[Any]", payload)
    if len(rows) != expected:
        raise RerankerUnavailable(f"TEI /rerank: {len(rows)} scores for {expected} texts")
    out: list[float | None] = [None] * expected
    for row in rows:
        if not isinstance(row, dict):
            raise RerankerUnavailable("TEI /rerank: an item is not an object")
        item = cast("dict[str, Any]", row)
        index, score = item.get("index"), item.get("score")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < expected:
            raise RerankerUnavailable("TEI /rerank: an item has no valid index")
        if out[index] is not None:
            raise RerankerUnavailable(f"TEI /rerank: index {index} appears twice")
        if not isinstance(score, int | float) or isinstance(score, bool):
            raise RerankerUnavailable("TEI /rerank: a score is not a number")
        if not 0.0 <= score <= 1.0:  # also false for NaN
            raise RerankerUnavailable("TEI /rerank: a score is outside [0, 1]")
        out[index] = float(score)
    return [s for s in out if s is not None]  # complete: `expected` distinct valid indexes


class TeiReranker:
    """Sends batches of at most `RERANK_BATCH_SIZE` texts, one request at a time. `truncate` is
    off (a pair over the model's input limit is an error, never a silently shortened text) and
    `raw_scores` is off (TEI applies the sigmoid, so scores are in [0, 1])."""

    def __init__(
        self,
        base_url: str,
        model_id: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = _TIMEOUT_SECONDS,
    ) -> None:
        self._url = base_url.rstrip("/") + "/rerank"
        self._model_id = model_id
        self._timeout_s = timeout_s
        self._client = client or httpx.AsyncClient()

    @property
    def model_id(self) -> str:
        return self._model_id

    async def aclose(self) -> None:
        await self._client.aclose()

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        items = list(texts)
        out: list[float] = []
        for start in range(0, len(items), RERANK_BATCH_SIZE):
            out.extend(await self._rerank_batch(query, items[start : start + RERANK_BATCH_SIZE]))
        return out

    async def _rerank_batch(self, query: str, batch: list[str]) -> list[float]:
        body = {"query": query, "texts": batch, "truncate": False, "raw_scores": False}
        try:
            response = await self._client.post(self._url, json=body, timeout=self._timeout_s)
        except httpx.HTTPError as exc:
            # The type only: the message of a transport error can carry request details.
            raise RerankerUnavailable(f"TEI /rerank: {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise RerankerUnavailable(f"TEI /rerank: HTTP {response.status_code}")
        try:
            payload: object = response.json()
        except ValueError as exc:
            raise RerankerUnavailable("TEI /rerank: the response is not JSON") from exc
        return _scores(payload, len(batch))


__all__ = ["RERANK_BATCH_SIZE", "Reranker", "RerankerUnavailable", "TeiReranker"]
