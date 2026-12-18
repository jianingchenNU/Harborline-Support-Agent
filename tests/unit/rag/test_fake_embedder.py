"""The fake embedder itself (M4.2b): "No TEI in CI (deterministic fake embedder in unit
tests)" — owner decision."""

from __future__ import annotations

import math

from fakes.embedder import EMBEDDING_DIM, FakeEmbedder, cosine


async def test_vectors_are_1024_dimensional_unit_vectors() -> None:
    vecs = await FakeEmbedder().embed(["Incoterms FOB Ningbo", "claims within 30 days", ""])
    for v in vecs:
        assert len(v) == EMBEDDING_DIM
        assert math.isclose(math.sqrt(sum(x * x for x in v)), 1.0, rel_tol=1e-9)


async def test_deterministic_and_identical_text_identical_vector() -> None:
    a = await FakeEmbedder().embed(["Who pays the duties?", "Who pays the duties?"])
    b = await FakeEmbedder().embed(["Who pays the duties?"])
    assert a[0] == a[1] == b[0]


async def test_case_is_ignored() -> None:
    a, b = await FakeEmbedder().embed(["Customs Broker", "customs broker"])
    assert a == b


async def test_related_text_is_closer_than_unrelated() -> None:
    q, related, unrelated = await FakeEmbedder().embed(
        [
            "who pays import duties under DAP",
            "under DAP the buyer pays import duties and VAT",
            "bank transfer fees for the telegraphic payment",
        ]
    )
    assert cosine(q, related) > cosine(q, unrelated)


async def test_records_calls() -> None:
    emb = FakeEmbedder()
    await emb.embed(["a", "b"])
    await emb.embed(["c"])
    assert emb.calls == [["a", "b"], ["c"]]
    assert emb.model_id == "fake-embedder-v1"
    assert FakeEmbedder(model_id="x").model_id == "x"
