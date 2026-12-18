"""Test doubles for the `rag` package (M4.2b): a deterministic embedder, a failing embedder,
and late-bound access to `rag` (the tests are written before the package exists, so a missing
implementation shows up as ModuleNotFoundError at the call, never as a collection error)."""

from __future__ import annotations

import hashlib
import importlib
import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

EMBEDDING_DIM = 1024
REPO_ROOT = Path(__file__).resolve().parents[2]
KB_DIR = REPO_ROOT / "kb"

_TOKEN = re.compile(r"[a-z0-9]+")


def rag_module(name: str) -> Any:
    """`rag_module("chunking")` -> the module `rag.chunking`."""
    return importlib.import_module(f"rag.{name}")


def _vector(text: str) -> list[float]:
    vec = [0.0] * EMBEDDING_DIM
    for token in _TOKEN.findall(text.lower()):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % EMBEDDING_DIM
        vec[index] += 1.0 if digest[4] % 2 == 0 else -1.0
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:  # no tokens, or tokens that cancel out: a fixed unit vector
        vec[0] = 1.0
        return vec
    return [v / norm for v in vec]


class FakeEmbedder:
    """Hashed bag of lower-cased word tokens: sha256(token) picks the index and the sign, so
    texts that share words have a higher cosine similarity. Records every call."""

    def __init__(self, model_id: str = "fake-embedder-v1") -> None:
        self.model_id = model_id
        self.calls: list[list[str]] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [_vector(t) for t in texts]

    @property
    def embedded_texts(self) -> list[str]:
        return [t for call in self.calls for t in call]


class FailingEmbedder(FakeEmbedder):
    """Raises `rag.embedding.EmbedderUnavailable` when any text of a call contains `marker`
    (so it fails on a given document whether the implementation embeds per document or in
    one batch)."""

    def __init__(self, marker: str, model_id: str = "fake-embedder-v1") -> None:
        super().__init__(model_id)
        self.marker = marker

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if any(self.marker in t for t in texts):
            raise rag_module("embedding").EmbedderUnavailable(f"fake outage on {self.marker}")
        return await super().embed(texts)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))
