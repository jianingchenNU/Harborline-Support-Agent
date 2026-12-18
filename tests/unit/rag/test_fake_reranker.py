"""The fake reranker itself (M4.3): deterministic, scores in [0, 1], records its calls."""

from __future__ import annotations

import pytest

from fakes.embedder import rag_module
from fakes.reranker import FailingReranker, FakeReranker


async def test_score_is_the_share_of_query_content_tokens_in_the_text() -> None:
    r = FakeReranker()
    scores = await r.rerank(
        "damage claim window",
        [
            "The damage claim window is short",
            "A claim about something",
            "Nothing relevant here",
            "DAMAGE, Claim; WINDOW!",
        ],
    )
    assert scores == pytest.approx([1.0, 1 / 3, 0.0, 1.0])


async def test_stop_words_do_not_count() -> None:
    r = FakeReranker()
    assert await r.rerank("what is the incoterm", ["the is what of"]) == [0.0]
    assert await r.rerank("what is the incoterm", ["our incoterm"]) == [1.0]


async def test_query_without_content_tokens_scores_zero() -> None:
    assert await FakeReranker().rerank("the of a", ["the of a", "x"]) == [0.0, 0.0]
    assert await FakeReranker().rerank("", ["x"]) == [0.0]


async def test_same_order_and_length_and_deterministic() -> None:
    texts = [f"text {i} claim" for i in range(7)]
    a = await FakeReranker().rerank("claim text 3", texts)
    b = await FakeReranker().rerank("claim text 3", texts)
    assert a == b
    assert len(a) == 7
    assert all(0.0 <= s <= 1.0 for s in a)
    assert await FakeReranker().rerank("claim", []) == []


async def test_records_calls_and_model_id() -> None:
    r = FakeReranker()
    await r.rerank("q one", ["a", "b"])
    await r.rerank("q two", ["c"])
    assert r.calls == [("q one", ["a", "b"]), ("q two", ["c"])]
    assert r.model_id == "fake-reranker-v1"
    assert FakeReranker(model_id="x").model_id == "x"


async def test_failing_reranker_raises_the_typed_error_and_records() -> None:
    r = FailingReranker()
    with pytest.raises(rag_module("rerank").RerankerUnavailable):
        await r.rerank("q", ["a"])
    assert r.calls == [("q", ["a"])]
