"""rag.embedding.TeiEmbedder over httpx.MockTransport (no network, no TEI)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from fakes.embedder import EMBEDDING_DIM, rag_module

BASE = "http://tei.test"


def vec(marker: float) -> list[float]:
    v = [0.0] * EMBEDDING_DIM
    v[0] = marker
    return v


def make(handler: Any, **kw: Any) -> Any:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return rag_module("embedding").TeiEmbedder(BASE, "BAAI/bge-m3", client=client, **kw)


def echo_index_handler(seen: list[httpx.Request]) -> Any:
    """Returns for text "t<N>" a vector whose first component is N."""

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        import json

        inputs = json.loads(req.content)["inputs"]
        return httpx.Response(200, json=[vec(float(t[1:])) for t in inputs])

    return handler


def test_constants() -> None:
    mod = rag_module("embedding")
    assert mod.EMBEDDING_DIM == 1024
    assert mod.EMBED_BATCH_SIZE == 32


def test_exception_and_model_id() -> None:
    mod = rag_module("embedding")
    assert issubclass(mod.EmbedderUnavailable, Exception)
    emb = make(lambda r: httpx.Response(200, json=[]))
    assert emb.model_id == "BAAI/bge-m3"


async def test_posts_to_embed_with_the_contract_body() -> None:
    import json

    seen: list[httpx.Request] = []
    emb = make(echo_index_handler(seen))
    out = await emb.embed(["t1", "t2"])
    assert [v[0] for v in out] == [1.0, 2.0]
    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert str(seen[0].url) == f"{BASE}/embed"
    assert json.loads(seen[0].content) == {
        "inputs": ["t1", "t2"],
        "normalize": True,
        "truncate": False,
    }


async def test_batches_of_at_most_32_preserving_order() -> None:
    import json

    seen: list[httpx.Request] = []
    emb = make(echo_index_handler(seen))
    out = await emb.embed([f"t{i}" for i in range(70)])
    assert [len(json.loads(r.content)["inputs"]) for r in seen] == [32, 32, 6]
    assert [v[0] for v in out] == [float(i) for i in range(70)]


async def test_exactly_32_texts_is_one_request() -> None:
    seen: list[httpx.Request] = []
    emb = make(echo_index_handler(seen))
    await emb.embed([f"t{i}" for i in range(32)])
    assert len(seen) == 1


async def test_empty_input_makes_no_request() -> None:
    seen: list[httpx.Request] = []
    emb = make(echo_index_handler(seen))
    assert await emb.embed([]) == []
    assert seen == []


@pytest.mark.parametrize("status", [400, 413, 429, 500, 503])
async def test_http_error_status_is_unavailable(status: int) -> None:
    emb = make(lambda r: httpx.Response(status, text="no"))
    with pytest.raises(rag_module("embedding").EmbedderUnavailable):
        await emb.embed(["t1"])


@pytest.mark.parametrize(
    "exc",
    [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), httpx.ConnectTimeout("slow")],
)
async def test_transport_error_and_timeout_are_unavailable(exc: Exception) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise exc

    emb = make(handler)
    with pytest.raises(rag_module("embedding").EmbedderUnavailable):
        await emb.embed(["t1"])


async def test_wrong_vector_count_is_unavailable() -> None:
    emb = make(lambda r: httpx.Response(200, json=[vec(1.0)]))
    with pytest.raises(rag_module("embedding").EmbedderUnavailable):
        await emb.embed(["t1", "t2"])


async def test_wrong_dimension_is_unavailable() -> None:
    emb = make(lambda r: httpx.Response(200, json=[[0.1, 0.2, 0.3]]))
    with pytest.raises(rag_module("embedding").EmbedderUnavailable):
        await emb.embed(["t1"])


async def test_malformed_body_is_unavailable() -> None:
    emb = make(lambda r: httpx.Response(200, text="not json"))
    with pytest.raises(rag_module("embedding").EmbedderUnavailable):
        await emb.embed(["t1"])


async def test_failure_of_a_later_batch_gives_no_partial_result() -> None:
    import json

    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 2:
            return httpx.Response(503)
        inputs = json.loads(req.content)["inputs"]
        return httpx.Response(200, json=[vec(1.0) for _ in inputs])

    emb = make(handler)
    with pytest.raises(rag_module("embedding").EmbedderUnavailable):
        await emb.embed([f"t{i}" for i in range(40)])
    assert calls == 2
