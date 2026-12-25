"""M9.1: the public demo has no search model. A search that is not stored is "unavailable", which
gives the ticket to a person (feature 04, kb_search); its text is not in the error."""

from __future__ import annotations

import pytest

from rag.embedding import EmbedderUnavailable
from rag.rerank import RerankerUnavailable
from rag.search_cache import KbCache, StoredEmbedder, StoredReranker


async def test_a_search_that_is_not_stored_is_unavailable() -> None:
    cache = KbCache.empty("e", "1", "r", "1")
    with pytest.raises(EmbedderUnavailable) as embed:
        await StoredEmbedder(cache).embed(["a buyer's words"])
    with pytest.raises(RerankerUnavailable) as rerank:
        await StoredReranker(cache).rerank("a buyer's words", ["a passage"])
    assert "words" not in f"{embed.value}{rerank.value}"
