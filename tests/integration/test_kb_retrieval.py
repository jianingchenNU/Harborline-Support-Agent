"""rag.retrieval against the dev Postgres (pgvector) with FakeEmbedder and FakeReranker (M4.3).

Needs `make up` + `make migrate` (revision 0004 applied). Each test runs inside one rolled-back
transaction (fakes.kb_pg.open_factory); the real `kb/` corpus and small synthetic documents are
ingested inside it. No network, no TEI, no real model.

Owner decisions that bind these tests:
- "The validity filter inside each branch before fusion": dense and full-text candidates are
  each filtered to status = 'published' AND effective_from <= now AND (effective_to IS NULL
  OR now < effective_to), so a superseded chunk can never take a candidate slot.
- "a test asserts that a superseded document contributes no register entry and no retrievable
  chunk."
- "TEI or reranker down gives a typed 'unavailable' result, never an empty one (constitution
  VIII); 'no chunk above the threshold' is a different result."
- "No query rewrite": the embedder receives exactly the buyer's text.
- features/04 is deferred to M6; scenario-level retrieval on real embeddings is M4.4.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fakes.embedder import FailingEmbedder, FakeEmbedder, rag_module
from fakes.kb_cache import rerank_texts
from fakes.kb_pg import (
    NOW,
    V4_PREFIX,
    V5_PREFIX,
    Factory,
    all_chunk_ids,
    count,
    ids_where_content_like,
    ingest,
    open_factory,
    real_corpus,
    synthetic,
)
from fakes.reranker import FailingReranker, FakeReranker

pytestmark = pytest.mark.integration


@pytest.fixture
async def factory() -> AsyncIterator[Factory]:
    async with open_factory() as fac:
        yield fac


@pytest.fixture
async def corpus(factory: Factory) -> Factory:
    await ingest(factory, real_corpus())
    return factory


def r() -> Any:
    return rag_module("retrieval")


async def vector(q: str) -> list[float]:
    return (await FakeEmbedder().embed([q]))[0]


async def dense(fac: Factory, q: str, *, now: datetime = NOW, k: int = 30) -> list[str]:
    async with fac() as s:
        return list(await r().dense_candidates(s, await vector(q), now=now, k=k))


async def fts(fac: Factory, q: str, *, now: datetime = NOW, k: int = 30) -> list[str]:
    async with fac() as s:
        return list(await r().fts_candidates(s, q, now=now, k=k))


async def run_search(
    fac: Factory,
    q: str,
    *,
    embedder: Any = None,
    reranker: Any = None,
    now: datetime = NOW,
    **params: Any,
) -> Any:
    async with fac() as s:
        return await r().search(
            s,
            q,
            embedder=embedder or FakeEmbedder(),
            reranker=reranker or FakeReranker(),
            now=now,
            params=r().RetrievalParams(**params),
        )


# --- superseded documents: stored, never retrievable ------------------------------------------

DAMAGE_QUERIES = [
    "damage claim window",
    "10 days damage claim",
    "Damage claims must be reported within 10 days of delivery, with photos of the cartons",
    "claims-returns-policy v4 damage claims within 10 days of delivery",
]


async def test_v4_chunks_are_stored_but_no_branch_returns_them(corpus: Factory) -> None:
    assert (
        await count(
            corpus, "SELECT count(*) FROM app.kb_chunks WHERE chunk_id LIKE :p", p=V4_PREFIX + "%"
        )
        > 0
    )
    for q in DAMAGE_QUERIES:
        for ids in (await dense(corpus, q), await fts(corpus, q)):
            assert ids, q
            assert not [i for i in ids if i.startswith(V4_PREFIX)], q


@pytest.mark.parametrize("q", DAMAGE_QUERIES)
async def test_search_never_returns_a_v4_chunk(corpus: Factory, q: str) -> None:
    out = await run_search(corpus, q, threshold=0.0)
    assert out.status == "ok"
    assert out.hits
    for c in (*out.candidates, *out.hits):
        assert not c.chunk_id.startswith(V4_PREFIX)
        assert not (c.doc_id == "claims-returns-policy" and c.version == "v4")


async def test_exact_v4_sentence_with_k_one_still_fills_the_slot_with_a_valid_chunk(
    corpus: Factory,
) -> None:
    """The filter is inside the branch: the best raw match is v4, yet k=1 returns a published
    chunk instead of an empty list (a filter after the limit would return nothing)."""
    q = (
        "Damage claims must be reported within 10 days of delivery, with photos of the cartons,"
        " the damaged items and the shipping marks."
    )
    v4_ids = await ids_where_content_like(
        corpus, "%within 10 days of delivery%", "claims-returns-policy"
    )
    assert [i for i in v4_ids if i.startswith(V4_PREFIX)]  # the v4 chunk exists
    for ids in (await dense(corpus, q, k=1), await fts(corpus, q, k=1)):
        assert len(ids) == 1
        assert not ids[0].startswith(V4_PREFIX)


async def test_before_v5_is_effective_neither_v4_nor_v5_is_retrievable(corpus: Factory) -> None:
    before = datetime(2026, 9, 15, tzinfo=UTC)
    q = "Damage claims must be reported within 10 days of delivery, with photos of the cartons"
    out = await run_search(corpus, q, now=before, threshold=0.0)
    ids = [*(await dense(corpus, q, now=before)), *(await fts(corpus, q, now=before))]
    ids += [c.chunk_id for c in out.candidates]
    assert ids
    assert not [i for i in ids if i.startswith((V4_PREFIX, "claims-returns-policy:v5:"))]
    # v5 is retrievable once it is effective
    after = await dense(corpus, q, now=datetime(2026, 10, 1, tzinfo=UTC))
    assert [i for i in after if i.startswith(V5_PREFIX)]


# --- validity window on synthetic documents ----------------------------------------------------

BODY = "The zyxquartz lantern procedure applies to every shipment."
Q = "zyxquartz lantern procedure"
D = datetime(2026, 12, 17, tzinfo=UTC)

VALIDITY = [
    # (id, document kwargs, now, retrievable)
    ("open-ended", {}, NOW, True),
    ("future-before", {"effective_from": "2027-01-01"}, NOW, False),
    ("future-after", {"effective_from": "2027-01-01"}, datetime(2027, 1, 2, tzinfo=UTC), True),
    ("expired", {"effective_from": "2026-01-01", "effective_to": "2026-06-01"}, NOW, False),
    ("from-boundary-equal", {"effective_from": "2026-12-17"}, D, True),
    (
        "from-boundary-before",
        {"effective_from": "2026-12-17"},
        D - timedelta(microseconds=1),
        False,
    ),
    ("to-boundary-equal", {"effective_from": "2026-01-01", "effective_to": "2026-12-17"}, D, False),
    (
        "to-boundary-before",
        {"effective_from": "2026-01-01", "effective_to": "2026-12-17"},
        D - timedelta(microseconds=1),
        True,
    ),
    ("draft", {"status": "draft"}, NOW, False),
    (
        "superseded-status-inside-window",
        {"status": "superseded", "effective_from": "2026-01-01", "effective_to": "2027-06-01"},
        NOW,
        False,
    ),
]


@pytest.mark.parametrize(("name", "kw", "now", "visible"), VALIDITY, ids=[v[0] for v in VALIDITY])
async def test_validity_window_in_both_branches_and_in_search(
    factory: Factory, name: str, kw: dict[str, str], now: datetime, visible: bool
) -> None:
    await ingest(factory, [synthetic("window-doc", BODY, **kw)])
    stored = await all_chunk_ids(factory)
    assert stored, name  # always stored, whatever its status
    for ids in (await dense(factory, Q, now=now), await fts(factory, Q, now=now)):
        assert (ids == stored) if visible else (ids == []), name
    out = await run_search(factory, Q, now=now, threshold=0.0)
    assert [c.chunk_id for c in out.candidates] == (stored if visible else [])
    assert out.status == ("ok" if visible else "no_match")


async def test_an_invalid_chunk_never_takes_a_candidate_slot(factory: Factory) -> None:
    await ingest(
        factory,
        [
            synthetic("old-doc", BODY, status="superseded", effective_to="2026-10-01"),
            synthetic("new-doc", "A zyxquartz lantern note for current shipments."),
        ],
    )
    stored_new = await ids_where_content_like(factory, "%current shipments%", "new-doc")
    assert len(stored_new) == 1
    assert await dense(factory, BODY, k=1) == stored_new
    assert await fts(factory, BODY, k=1) == stored_new


# --- full-text branch -------------------------------------------------------------------------


async def test_hs_code_query_finds_the_customs_chunk_by_full_text(corpus: Factory) -> None:
    q = "Is HS 6912.00 correct for SKU 85123A?"
    want = await ids_where_content_like(corpus, "%6912%", "customs-faq")
    assert want
    found = await fts(corpus, q)
    assert set(want) <= set(found)
    out = await run_search(corpus, q)
    by_id = {c.chunk_id: c for c in out.candidates}
    for cid in want:
        assert cid in by_id
        assert by_id[cid].fts_rank is not None
        assert by_id[cid].fts_rank >= 1


async def test_full_text_stems_claims_to_claim(factory: Factory) -> None:
    await ingest(factory, [synthetic("stem-doc", "Please report a claim promptly.")])
    assert await fts(factory, "claims") == await all_chunk_ids(factory)


async def test_full_text_finds_an_exact_product_code_case_insensitively(factory: Factory) -> None:
    await ingest(
        factory,
        [
            synthetic("code-doc", "Item 85123A is a ceramic lantern."),
            synthetic("other-doc", "Item 99999B is a glass bowl."),
        ],
    )
    hit = await ids_where_content_like(factory, "%85123A%", "code-doc")
    assert hit
    assert await fts(factory, "85123a") == hit
    assert await fts(factory, "Is SKU 85123A in stock?") == hit


async def test_full_text_returns_best_first_and_at_most_k(corpus: Factory) -> None:
    ids = await fts(corpus, "shipping delay port customs documents", k=5)
    assert 1 <= len(ids) <= 5
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize(
    "q",
    [
        "'); DROP TABLE app.kb_chunks; --",
        "a & | ! (",
        "!claim | !refund & (shipping)",
        "foo:* bar<->baz",
        "x\\y 'quoted' \"dq\"",
        "&&&&",
        "((((",
        "' OR 1=1 --",
        "\u0000 null byte",
        "\x00",
    ],
)
async def test_hostile_queries_never_raise(factory: Factory, q: str) -> None:
    await ingest(factory, [synthetic("hostile-doc", "A claim about a refund and shipping.")])
    for ids in (await fts(factory, q), await dense(factory, q)):
        assert isinstance(ids, list)
    out = await run_search(factory, q)
    assert out.status in {"ok", "no_match"}
    assert await count(factory, "SELECT count(*) FROM app.kb_chunks") > 0  # table still there


@pytest.mark.parametrize("q", ["", "   ", "&|!()", "'\"\\<>:*", "... --- ///"])
async def test_a_query_without_usable_terms_gives_an_empty_full_text_list(
    factory: Factory, q: str
) -> None:
    await ingest(factory, [synthetic("terms-doc", "A claim about a refund.")])
    assert await fts(factory, q) == []


# --- fusion, rerank, threshold, cap -------------------------------------------------------------

DAP_QUERY = "Who pays import duties and VAT under DAP shipping?"


async def test_hits_are_the_top_six_by_score_once_the_top_score_clears_the_threshold(
    corpus: Factory,
) -> None:
    """Owner ruling 2026-12-18: "the threshold gates answer-or-abstain on the top score, then
    the top 6 are returned": the hits are the top six candidates, whatever their own score."""
    out = await run_search(corpus, DAP_QUERY, reranker=FakeReranker(), threshold=0.2)
    assert out.status == "ok"
    assert out.reason is None
    assert len(out.hits) == 6
    assert out.hits[0].rerank_score is not None
    assert out.hits[0].rerank_score >= 0.2
    keys = [(-(h.rerank_score or 0.0), h.chunk_id) for h in out.hits]
    assert keys == sorted(keys)
    assert [h.chunk_id for h in out.hits] == [c.chunk_id for c in out.candidates[:6]]


async def test_hits_include_candidates_whose_own_score_is_below_the_threshold(
    corpus: Factory,
) -> None:
    probe = await run_search(corpus, DAP_QUERY, threshold=0.0)
    top = probe.candidates[0].rerank_score
    assert top is not None
    assert any((c.rerank_score or 0.0) < top for c in probe.candidates[:6])  # data precondition
    out = await run_search(corpus, DAP_QUERY, threshold=top)  # the top score is the threshold
    assert out.status == "ok"
    assert [h.chunk_id for h in out.hits] == [c.chunk_id for c in probe.candidates[:6]]
    assert any((h.rerank_score or 0.0) < top for h in out.hits)


async def test_a_top_score_equal_to_the_threshold_answers_and_just_above_abstains(
    corpus: Factory,
) -> None:
    probe = await run_search(corpus, DAP_QUERY, threshold=0.0)
    top = probe.candidates[0].rerank_score
    assert top is not None
    assert top < 1.0
    assert (await run_search(corpus, DAP_QUERY, threshold=top)).status == "ok"
    above = await run_search(corpus, DAP_QUERY, threshold=min(1.0, top + 1e-6))
    assert above.status == "no_match"
    assert above.hits == ()
    assert above.reason is None


async def test_default_threshold_gates_on_the_top_score(corpus: Factory) -> None:
    out = await run_search(corpus, DAP_QUERY)
    assert len(out.hits) <= 6
    top = out.candidates[0].rerank_score or 0.0
    assert (out.status == "ok") == (top >= r().RetrievalParams().threshold)
    assert bool(out.hits) == (out.status == "ok")


async def test_the_reranker_gets_one_call_with_at_most_rerank_k_candidate_texts(
    corpus: Factory,
) -> None:
    rr, emb = FakeReranker(), FakeEmbedder()
    out = await run_search(corpus, DAP_QUERY, embedder=emb, reranker=rr)
    assert len(rr.calls) == 1
    query, texts = rr.calls[0]
    assert query == DAP_QUERY  # the buyer's own text, no rewrite
    assert len(texts) == 20  # the corpus has far more than 20 valid chunks
    assert len(out.candidates) == 20
    assert emb.calls == [[DAP_QUERY]]
    # the scores belong to the candidates: re-score the texts in the order they were sent
    params = r().RetrievalParams()  # the frozen defaults the search ran with
    fused = r().rrf_fuse(
        [await dense(corpus, DAP_QUERY), await fts(corpus, DAP_QUERY)],
        [params.dense_weight, params.fts_weight],
        params.rrf_k,
    )
    sent_ids = [chunk_id for chunk_id, _ in fused[:20]]
    by_id = {c.chunk_id: c.rerank_score for c in out.candidates}
    assert [by_id[i] for i in sent_ids] == pytest.approx(
        await FakeReranker().rerank(DAP_QUERY, texts)
    )


async def test_the_reranker_receives_title_dash_section_and_text_not_the_context_header(
    corpus: Factory,
) -> None:
    """Owner ruling 2026-12-18: short reranker header "title — section"."""
    rr = FakeReranker()
    await run_search(corpus, DAP_QUERY, reranker=rr)
    _, texts = rr.calls[0]
    params = r().RetrievalParams()  # the frozen defaults the search ran with
    fused = r().rrf_fuse(
        [await dense(corpus, DAP_QUERY), await fts(corpus, DAP_QUERY)],
        [params.dense_weight, params.fts_weight],
        params.rrf_k,
    )
    expected = rerank_texts()
    assert texts == [expected[chunk_id] for chunk_id, _ in fused[:20]]
    for t in texts:
        assert not t.startswith("Document:")
        assert "Effective: from" not in t
        assert " (" + "claims-returns-policy" not in t  # no "(doc_id version)" in the header


async def test_a_synthetic_chunk_is_sent_as_title_dash_section_blank_line_text(
    factory: Factory,
) -> None:
    await ingest(factory, [synthetic("zeta-doc", "Zeta body text.", title="Zeta Guide")])
    rr = FakeReranker()
    out = await run_search(factory, "zeta body", reranker=rr, threshold=0.0)
    assert rr.calls[0][1] == ["Zeta Guide — Section\n\nZeta body text."]
    # what is stored, embedded and shown is still the full context header
    (candidate,) = out.candidates
    assert candidate.content.startswith("Document: Zeta Guide (zeta-doc v1)\n")
    assert "Effective: from 2026-01-01" in candidate.content


async def test_candidates_keep_the_full_chunk_content_with_header(corpus: Factory) -> None:
    out = await run_search(corpus, DAP_QUERY, reranker=FakeReranker())
    full = {c.chunk_id: c.content for c in corpus_chunk_objects()}
    for c in out.candidates:
        assert c.content == full[c.chunk_id]
        assert c.content.startswith("Document: ")


def corpus_chunk_objects() -> list[Any]:
    chunking = rag_module("chunking")
    return [ch for d in real_corpus() for ch in chunking.chunk_document(d)]


async def test_rerank_k_is_a_parameter(corpus: Factory) -> None:
    rr = FakeReranker()
    out = await run_search(corpus, DAP_QUERY, reranker=rr, rerank_k=5)
    assert len(rr.calls) == 1
    assert len(rr.calls[0][1]) == 5
    assert len(out.candidates) == 5


async def test_candidates_are_the_reranked_order_before_the_gate(corpus: Factory) -> None:
    """`SearchOutcome.candidates`: every reranked candidate with its score, best first (ties by
    chunk id), whatever the gate decided; the evaluation's ungated ranking is read from it."""
    for threshold in (0.0, 0.99):  # answer and abstain alike
        out = await run_search(corpus, DAP_QUERY, threshold=threshold)
        assert len(out.candidates) == 20
        assert all(c.rerank_score is not None for c in out.candidates)
        keys = [(-(c.rerank_score or 0.0), c.chunk_id) for c in out.candidates]
        assert keys == sorted(keys)
        if out.status == "ok":
            assert [h.chunk_id for h in out.hits] == [c.chunk_id for c in out.candidates[:6]]


async def test_candidates_hold_the_fused_top_with_ranks_and_rrf_scores(corpus: Factory) -> None:
    out = await run_search(corpus, DAP_QUERY, rrf_k=60, dense_weight=1.0, fts_weight=1.0)
    dense_ids = await dense(corpus, DAP_QUERY)
    fts_ids = await fts(corpus, DAP_QUERY)
    fused = r().rrf_fuse([dense_ids, fts_ids], [1, 1], 60)[:20]
    assert {c.chunk_id for c in out.candidates} == {i for i, _ in fused}
    both = [c for c in out.candidates if c.dense_rank and c.fts_rank]
    assert both  # the same question reaches some chunks by both branches
    for c in out.candidates:
        assert c.dense_rank is not None or c.fts_rank is not None
        want = sum(1 / (60 + rank) for rank in (c.dense_rank, c.fts_rank) if rank is not None)
        assert c.rrf_score == pytest.approx(want)
        assert c.dense_rank == (
            dense_ids.index(c.chunk_id) + 1 if c.chunk_id in dense_ids else None
        )
        assert c.fts_rank == (fts_ids.index(c.chunk_id) + 1 if c.chunk_id in fts_ids else None)


async def test_branch_weights_change_the_fused_candidate_set(corpus: Factory) -> None:
    only_dense = await run_search(corpus, DAP_QUERY, fts_weight=0.001, rerank_k=10)
    only_fts = await run_search(corpus, DAP_QUERY, dense_weight=0.001, rerank_k=10)
    dense_ids = await dense(corpus, DAP_QUERY)
    fts_ids = await fts(corpus, DAP_QUERY)
    assert {c.chunk_id for c in only_dense.candidates} == set(dense_ids[:10])
    assert {c.chunk_id for c in only_fts.candidates} == set(fts_ids[:10])


async def test_top_k_one_gives_the_best_hit_only(corpus: Factory) -> None:
    full = await run_search(corpus, DAP_QUERY, threshold=0.2)
    one = await run_search(corpus, DAP_QUERY, threshold=0.2, top_k=1)
    assert len(one.hits) == 1
    assert one.hits[0].chunk_id == full.hits[0].chunk_id


async def test_a_threshold_above_the_best_score_is_no_match_not_unavailable(
    corpus: Factory,
) -> None:
    out = await run_search(corpus, "zzzunknownword damage", threshold=0.9)
    assert out.candidates  # something was retrieved and reranked ...
    assert out.status == "no_match"  # ... but nothing cleared the threshold
    assert out.hits == ()
    assert out.reason is None


async def test_no_candidates_at_all_is_no_match_and_the_reranker_is_not_called(
    factory: Factory,
) -> None:
    rr = FakeReranker()
    out = await run_search(factory, "damage claim window", reranker=rr)  # empty kb tables
    assert out.status == "no_match"
    assert out.hits == ()
    assert out.candidates == ()
    assert rr.calls == []


async def test_search_is_deterministic(corpus: Factory) -> None:
    a = await run_search(corpus, DAP_QUERY)
    b = await run_search(corpus, DAP_QUERY)
    assert [c.chunk_id for c in a.hits] == [c.chunk_id for c in b.hits]
    assert [c.chunk_id for c in a.candidates] == [c.chunk_id for c in b.candidates]


async def test_hit_carries_document_identity_for_citations(corpus: Factory) -> None:
    out = await run_search(corpus, DAP_QUERY, threshold=0.2)
    for h in out.hits:
        assert h.chunk_id == f"{h.doc_id}:{h.version}:{h.chunk_id.rsplit(':', 1)[1]}"
        assert h.title
        assert h.section_path[0] == h.title
        assert isinstance(h.section_path, tuple)
        assert h.content
        assert dataclasses.is_dataclass(h)


# --- unavailable is a typed result, never an empty one ----------------------------------------


async def test_embedder_down_is_unavailable(corpus: Factory) -> None:
    q = "damage claim window"
    rr = FakeReranker()
    out = await run_search(corpus, q, embedder=FailingEmbedder(marker="damage"), reranker=rr)
    assert out.status == "unavailable"
    assert out.reason == "embedder_unavailable"
    assert out.hits == ()
    assert rr.calls == []


async def test_reranker_down_is_unavailable_and_never_falls_back(corpus: Factory) -> None:
    out = await run_search(corpus, DAP_QUERY, reranker=FailingReranker())
    assert out.status == "unavailable"
    assert out.reason == "reranker_unavailable"
    assert out.hits == ()


async def test_the_three_statuses_are_distinct(corpus: Factory) -> None:
    ok = await run_search(corpus, DAP_QUERY, threshold=0.2)
    no_match = await run_search(corpus, "zzzunknownword damage", threshold=0.9)
    unavailable = await run_search(corpus, DAP_QUERY, reranker=FailingReranker())
    assert (ok.status, no_match.status, unavailable.status) == ("ok", "no_match", "unavailable")
    assert len({ok.status, no_match.status, unavailable.status}) == 3
    assert (ok.reason, no_match.reason) == (None, None)


# --- spans (OpenTelemetry, tracer "rag.retrieval"); the query text is PII and stays off them ---


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    assert isinstance(provider, TracerProvider)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield exporter
    exporter.clear()


SECRET_QUERY = "Who pays import duties under DAP? my email is secret.buyer@example.com"


def all_text(span: Any) -> list[str]:
    values = [span.name, *(str(v) for v in (span.attributes or {}).values())]
    for ev in span.events:
        values.append(ev.name)
        values.extend(str(v) for v in (ev.attributes or {}).values())
    return values


async def test_spans_of_a_successful_search(corpus: Factory, spans: InMemorySpanExporter) -> None:
    out = await run_search(corpus, SECRET_QUERY, threshold=0.0)
    finished = spans.get_finished_spans()
    by_name = {s.name: s for s in finished}
    assert {
        "retrieval.search",
        "retrieval.embed",
        "retrieval.dense",
        "retrieval.fts",
        "retrieval.fuse",
        "retrieval.rerank",
    } <= set(by_name)
    root = by_name["retrieval.search"]
    for name in ("embed", "dense", "fts", "fuse", "rerank"):
        child = by_name[f"retrieval.{name}"]
        assert child.parent is not None
        assert root.context is not None
        assert child.parent.span_id == root.context.span_id
    for s in finished:
        if s.name.startswith("retrieval."):
            assert s.instrumentation_scope is not None
            assert s.instrumentation_scope.name == "rag.retrieval"
    assert root.attributes is not None
    assert root.attributes["retrieval.status"] == "ok"
    assert root.attributes["retrieval.hits"] == len(out.hits)
    assert root.attributes["retrieval.candidates"] == len(out.candidates)


async def test_no_span_carries_the_query_text(corpus: Factory, spans: InMemorySpanExporter) -> None:
    await run_search(corpus, SECRET_QUERY)
    await run_search(corpus, SECRET_QUERY, reranker=FailingReranker())
    await run_search(corpus, SECRET_QUERY, embedder=FailingEmbedder(marker="secret"))
    finished = spans.get_finished_spans()
    assert finished
    for s in finished:
        for value in all_text(s):
            assert "secret.buyer@example.com" not in value
            assert SECRET_QUERY not in value


async def test_spans_of_an_unavailable_search(corpus: Factory, spans: InMemorySpanExporter) -> None:
    await run_search(corpus, DAP_QUERY, reranker=FailingReranker())
    root = next(s for s in spans.get_finished_spans() if s.name == "retrieval.search")
    assert root.attributes is not None
    assert root.attributes["retrieval.status"] == "unavailable"
    assert root.attributes["retrieval.hits"] == 0
    spans.clear()
    await run_search(corpus, DAP_QUERY, embedder=FailingEmbedder(marker="DAP"))
    names = {s.name for s in spans.get_finished_spans()}
    assert "retrieval.search" in names
    assert "retrieval.embed" in names
    assert "retrieval.rerank" not in names
