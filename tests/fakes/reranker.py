"""Test doubles for `rag.rerank` (M4.3): a deterministic reranker and a failing one. No TEI,
no model. Late-bound access to `rag` comes from `fakes.embedder.rag_module`."""

from __future__ import annotations

import re
from collections.abc import Sequence

from fakes.embedder import rag_module

_WORD = re.compile(r"[a-z0-9]+")

# Small fixed English stop-word list: these never count as content tokens of a query.
STOP_WORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from",
        "how", "i", "if", "in", "is", "it", "of", "on", "or", "our", "the", "to", "we", "what",
        "when", "which", "who", "with", "you", "your",
    }
)  # fmt: skip


def content_tokens(text: str) -> list[str]:
    """Lower-cased word tokens minus the stop words, in order, duplicates kept."""
    return [t for t in _WORD.findall(text.lower()) if t not in STOP_WORDS]


class FakeReranker:
    """Score in [0, 1] = share of the query's distinct content tokens that occur in the text
    (0.0 when the query has no content token). Records every call."""

    def __init__(self, model_id: str = "fake-reranker-v1") -> None:
        self.model_id = model_id
        self.calls: list[tuple[str, list[str]]] = []

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        self.calls.append((query, list(texts)))
        wanted = set(content_tokens(query))
        if not wanted:
            return [0.0 for _ in texts]
        return [len(wanted & set(_WORD.findall(t.lower()))) / len(wanted) for t in texts]


class FailingReranker(FakeReranker):
    """Raises `rag.rerank.RerankerUnavailable` on every call (still records it)."""

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        self.calls.append((query, list(texts)))
        raise rag_module("rerank").RerankerUnavailable("fake outage")
