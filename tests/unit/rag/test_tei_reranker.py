"""rag.rerank.TeiReranker over httpx.MockTransport (no network, no TEI).

Owner decision: "TEI or reranker down gives a typed 'unavailable' result, never an empty one
(constitution VIII)" - so every failure mode raises RerankerUnavailable and a partial result
never escapes."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from fakes.embedder import rag_module

BASE = "http://tei-rerank.test"
MODEL = "BAAI/bge-reranker-v2-m3"


def make(handler: Any, **kw: Any) -> Any:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return rag_module("rerank").TeiReranker(BASE, MODEL, client=client, **kw)


def score_by_number_handler(seen: list[httpx.Request], *, shuffle: bool = True) -> Any:
    """Text "t<N>" gets score N/1000; the answer is sorted by score (as TEI does)."""

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        texts = json.loads(req.content)["texts"]
        items = [{"index": i, "score": int(t[1:]) / 1000} for i, t in enumerate(texts)]
        if shuffle:
            items.sort(key=lambda d: -d["score"])
        return httpx.Response(200, json=items)

    return handler


def test_constants_and_exception() -> None:
    mod = rag_module("rerank")
    assert mod.RERANK_BATCH_SIZE == 32
    assert issubclass(mod.RerankerUnavailable, Exception)
    rr = make(lambda r: httpx.Response(200, json=[]))
    assert rr.model_id == MODEL


async def test_posts_to_rerank_with_the_contract_body() -> None:
    seen: list[httpx.Request] = []
    rr = make(score_by_number_handler(seen))
    out = await rr.rerank("who pays", ["t10", "t20"])
    assert out == pytest.approx([0.01, 0.02])
    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert str(seen[0].url) == f"{BASE}/rerank"
    assert json.loads(seen[0].content) == {
        "query": "who pays",
        "texts": ["t10", "t20"],
        "truncate": False,
        "raw_scores": False,
    }


async def test_scores_are_returned_in_input_order_whatever_the_response_order() -> None:
    seen: list[httpx.Request] = []
    rr = make(score_by_number_handler(seen, shuffle=True))
    texts = [f"t{n}" for n in (500, 100, 900, 300, 700)]
    out = await rr.rerank("q", texts)
    assert out == pytest.approx([0.5, 0.1, 0.9, 0.3, 0.7])


async def test_batches_of_at_most_32_preserving_order() -> None:
    seen: list[httpx.Request] = []
    rr = make(score_by_number_handler(seen))
    out = await rr.rerank("q", [f"t{i}" for i in range(70)])
    assert [len(json.loads(r.content)["texts"]) for r in seen] == [32, 32, 6]
    assert {json.loads(r.content)["query"] for r in seen} == {"q"}
    assert out == pytest.approx([i / 1000 for i in range(70)])


async def test_exactly_32_texts_is_one_request() -> None:
    seen: list[httpx.Request] = []
    rr = make(score_by_number_handler(seen))
    await rr.rerank("q", [f"t{i}" for i in range(32)])
    assert len(seen) == 1


async def test_empty_input_makes_no_request() -> None:
    seen: list[httpx.Request] = []
    rr = make(score_by_number_handler(seen))
    assert await rr.rerank("q", []) == []
    assert seen == []


@pytest.mark.parametrize("status", [400, 413, 422, 429, 500, 503])
async def test_http_error_status_is_unavailable(status: int) -> None:
    rr = make(lambda r: httpx.Response(status, text="no"))
    with pytest.raises(rag_module("rerank").RerankerUnavailable):
        await rr.rerank("q", ["t1"])


@pytest.mark.parametrize(
    "exc",
    [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), httpx.ConnectTimeout("slow")],
)
async def test_transport_error_and_timeout_are_unavailable(exc: Exception) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise exc

    rr = make(handler)
    with pytest.raises(rag_module("rerank").RerankerUnavailable):
        await rr.rerank("q", ["t1"])


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"index": 0, "score": 0.5}),  # not a list
        httpx.Response(200, json=[{"index": 0, "score": 0.5}]),  # wrong count (2 texts)
        httpx.Response(200, json=[{"index": 0, "score": 0.5}] * 2),  # duplicate index
        httpx.Response(200, json=[{"index": 0, "score": 0.5}, {"index": 2, "score": 0.5}]),
        httpx.Response(200, json=[{"index": 0, "score": 0.5}, {"index": -1, "score": 0.5}]),
        httpx.Response(200, json=[{"index": 0, "score": 0.5}, {"score": 0.5}]),  # no index
        httpx.Response(200, json=[{"index": 0, "score": 0.5}, {"index": 1}]),  # no score
        httpx.Response(200, json=[{"index": 0, "score": 0.5}, {"index": 1, "score": 1.5}]),
        httpx.Response(200, json=[{"index": 0, "score": 0.5}, {"index": 1, "score": -0.1}]),
        httpx.Response(200, json=[{"index": 0, "score": 0.5}, {"index": 1, "score": "0.5"}]),
        httpx.Response(200, json=[{"index": 0, "score": 0.5}, {"index": 1, "score": None}]),
        httpx.Response(200, json=[{"index": 0, "score": 0.5}, {"index": 1, "score": True}]),
        httpx.Response(200, json=[{"index": 0, "score": 0.5}, {"index": "1", "score": 0.5}]),
        httpx.Response(200, json=[0.5, 0.5]),  # not objects
    ],
)
async def test_malformed_answers_are_unavailable(response: httpx.Response) -> None:
    rr = make(lambda r: response)
    with pytest.raises(rag_module("rerank").RerankerUnavailable):
        await rr.rerank("q", ["t1", "t2"])


async def test_scores_at_the_bounds_are_accepted() -> None:
    rr = make(
        lambda r: httpx.Response(200, json=[{"index": 0, "score": 0.0}, {"index": 1, "score": 1.0}])
    )
    assert await rr.rerank("q", ["t1", "t2"]) == [0.0, 1.0]


async def test_failure_of_a_later_batch_gives_no_partial_result() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 2:
            return httpx.Response(503)
        texts = json.loads(req.content)["texts"]
        return httpx.Response(200, json=[{"index": i, "score": 0.5} for i in range(len(texts))])

    rr = make(handler)
    with pytest.raises(rag_module("rerank").RerankerUnavailable):
        await rr.rerank("q", [f"t{i}" for i in range(40)])
    assert calls == 2
