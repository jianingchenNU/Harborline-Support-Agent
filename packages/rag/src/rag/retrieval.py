"""Hybrid retrieval over `app.kb_chunks` (plan §6): dense and full-text candidates, each
filtered by validity inside its own query, weighted RRF, one rerank call, the gate on the top
score, cap.

The reranker receives `rerank_text` ("title — section", blank line, section text), not the
stored content with its full context header. The threshold decides answer-or-abstain on the
TOP rerank score; when it answers, the top `min(top_k, 6)` candidates by score are the hits,
whatever their own score (owner ruling 2026-12-18).

The buyer's text is used as it is: no rewrite and no model call other than the embedder and
the reranker. Either of them failing gives a typed `unavailable` outcome, never an empty one
and never un-reranked results (constitution VIII). The query text is PII and never goes on a
span.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from opentelemetry.trace import Span
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from common import tracing
from rag.chunking import rerank_text, section_text
from rag.embedding import EMBEDDING_DIM, Embedder, EmbedderUnavailable
from rag.rerank import Reranker, RerankerUnavailable

MAX_TOP_K = 6
MAX_FTS_TERMS = 32


Status = Literal["ok", "no_match", "unavailable"]


@dataclass(frozen=True, slots=True)
class RetrievalParams:
    dense_k: int = 30  # candidates of the dense branch
    fts_k: int = 30  # candidates of the full-text branch
    # The defaults are the parameters fixed on the dev split and measured once on the test
    # split (evals/kb/params.json, 2026-12-18); a test keeps the two equal. Changing one is a
    # retrieval change and needs a new test sample (tasks.md M4.4).
    rrf_k: int = 10
    dense_weight: float = 1.0
    fts_weight: float = 0.25
    rerank_k: int = 20  # fused candidates sent to the reranker
    # The top rerank score must reach it, or the outcome is no_match.
    threshold: float = 0.0017342860170183301
    top_k: int = MAX_TOP_K

    def __post_init__(self) -> None:
        for name in ("dense_k", "fts_k", "rrf_k", "rerank_k"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if not 1 <= self.top_k <= MAX_TOP_K:
            raise ValueError(f"top_k must be between 1 and {MAX_TOP_K}")
        if self.dense_weight < 0 or self.fts_weight < 0:
            raise ValueError("branch weights must not be negative")
        if not 0.0 <= self.threshold <= 1.0:
            raise ValueError("threshold must be within [0, 1]")


@dataclass(frozen=True, slots=True)
class Candidate:
    chunk_id: str
    doc_id: str
    version: str
    title: str
    section_path: tuple[str, ...]
    content: str
    dense_rank: int | None  # 1-based position in the dense branch, None if absent
    fts_rank: int | None  # 1-based position in the full-text branch, None if absent
    rrf_score: float
    rerank_score: float | None


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    """`candidates`: everything that was reranked, with its score, best first (ties by chunk
    id), whatever the gate decided (the eval harness reads the ungated ranking from it).
    `hits`: the first `top_k` of them when the top score is at least the threshold, else empty
    (`no_match`); a hit's own score may be below the threshold. `reason` is set only when
    `status` is `unavailable`."""

    status: Status
    hits: tuple[Candidate, ...]
    reason: str | None
    candidates: tuple[Candidate, ...]


def rrf_fuse(
    rankings: Sequence[Sequence[str]], weights: Sequence[float], k: int
) -> list[tuple[str, float]]:
    """Weighted reciprocal rank fusion: score(id) = sum of weight / (k + rank) over the rankings
    that hold the id (rank is 1-based). Best first; equal scores by id ascending."""
    scores: dict[str, float] = {}
    for ranking, weight in zip(rankings, weights, strict=True):
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + weight / (k + rank)
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))


def apply_gate(
    scored: Sequence[tuple[str, float]], *, threshold: float, top_k: int
) -> list[tuple[str, float]]:
    """The answer-or-abstain gate on `[(chunk_id, rerank_score), ...]` (any order): `[]` when
    nothing was scored or the highest score is below the threshold; otherwise the top
    `min(top_k, MAX_TOP_K)` pairs by score (ties by chunk id), including pairs whose own score
    is below the threshold. A top score equal to the threshold answers."""
    if top_k < 1:
        raise ValueError("top_k must be at least 1")
    ordered = sorted(scored, key=lambda pair: (-pair[1], pair[0]))
    if not ordered or ordered[0][1] < threshold:
        return []
    return ordered[: min(top_k, MAX_TOP_K)]


# Runs of letters and digits, joined by single `.`, `/` or `-`: "6912.00", "b/l", "85123a".
_TERM = re.compile(r"[^\W_]+(?:[./-][^\W_]+)*")


def fts_terms(query: str) -> list[str]:
    """The distinct lower-cased terms of the query, in order, at most `MAX_FTS_TERMS`. Splits
    only: nothing is added or rewritten, and no tsquery operator can survive."""
    out: list[str] = []
    for term in _TERM.findall(query.lower()):
        if term not in out:
            out.append(term)
            if len(out) == MAX_FTS_TERMS:
                break
    return out


# The validity filter is part of each branch's own query (before its LIMIT), so a superseded,
# draft, future or expired chunk never takes a candidate slot.
# Exact nearest neighbours: the valid chunks are materialised first and then sorted, so the
# HNSW index is never used here. An index scan combined with the validity filter can return
# fewer than k rows; with a KB of about a hundred chunks the exact scan costs nothing.
_DENSE_SQL = text(
    "WITH valid AS MATERIALIZED ("
    " SELECT c.chunk_id, c.embedding FROM app.kb_chunks c"
    " JOIN app.kb_documents d ON d.id = c.document_id"
    " WHERE d.status = 'published' AND d.effective_from <= :now"
    " AND (d.effective_to IS NULL OR :now < d.effective_to))"
    " SELECT chunk_id FROM valid"
    " ORDER BY embedding <=> CAST(:vector AS vector), chunk_id LIMIT :k"
)

# OR over the terms. Each term matches by its English stem or as the exact `simple` lexeme
# (kb_chunks.tsv holds both); a term that is an English stop word is dropped, otherwise "is"
# or "the" would match every chunk through the `simple` half. Rank: sum over the matched terms.
_FTS_SQL = text(
    "WITH terms AS ("
    " SELECT plainto_tsquery('english', t) || plainto_tsquery('simple', t) AS q"
    " FROM unnest(CAST(:terms AS text[])) AS t"
    " WHERE length(to_tsvector('english', t)) > 0)"
    " SELECT c.chunk_id FROM app.kb_chunks c"
    " JOIN app.kb_documents d ON d.id = c.document_id"
    " JOIN terms ON c.tsv @@ terms.q"
    " WHERE d.status = 'published' AND d.effective_from <= :now"
    " AND (d.effective_to IS NULL OR :now < d.effective_to)"
    " GROUP BY c.chunk_id"
    " ORDER BY sum(ts_rank(c.tsv, terms.q)) DESC, c.chunk_id LIMIT :k"
)

_DETAILS_SQL = text(
    "SELECT c.chunk_id, d.doc_id, d.version, d.title, c.section_path, c.content"
    " FROM app.kb_chunks c JOIN app.kb_documents d ON d.id = c.document_id"
    " WHERE c.chunk_id = ANY(CAST(:ids AS text[]))"
)


def _require_aware(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")


async def dense_candidates(
    session: AsyncSession, query_vector: Sequence[float], *, now: datetime, k: int
) -> list[str]:
    """chunk_ids of the k valid chunks nearest to the vector (cosine), nearest first."""
    _require_aware(now)
    literal = "[" + ",".join(repr(float(v)) for v in query_vector) + "]"
    rows = await session.execute(_DENSE_SQL, {"vector": literal, "now": now, "k": k})
    return [row[0] for row in rows.all()]


async def fts_candidates(session: AsyncSession, query: str, *, now: datetime, k: int) -> list[str]:
    """chunk_ids of the k valid chunks that best match any term of the query, best first."""
    _require_aware(now)
    terms = fts_terms(query)
    if not terms:
        return []
    rows = await session.execute(_FTS_SQL, {"terms": terms, "now": now, "k": k})
    return [row[0] for row in rows.all()]


async def _load(
    session: AsyncSession,
    fused: Sequence[tuple[str, float]],
    dense_ids: Sequence[str],
    fts_ids: Sequence[str],
) -> list[Candidate]:
    rows = await session.execute(_DETAILS_SQL, {"ids": [chunk_id for chunk_id, _ in fused]})
    by_id = {row[0]: row for row in rows.all()}
    dense_rank = {chunk_id: rank for rank, chunk_id in enumerate(dense_ids, start=1)}
    fts_rank = {chunk_id: rank for rank, chunk_id in enumerate(fts_ids, start=1)}
    return [
        Candidate(
            chunk_id=chunk_id,
            doc_id=by_id[chunk_id][1],
            version=by_id[chunk_id][2],
            title=by_id[chunk_id][3],
            section_path=tuple(by_id[chunk_id][4]),
            content=by_id[chunk_id][5],
            dense_rank=dense_rank.get(chunk_id),
            fts_rank=fts_rank.get(chunk_id),
            rrf_score=score,
            rerank_score=None,
        )
        for chunk_id, score in fused
    ]


def _finish(
    span: Span,
    status: Status,
    *,
    hits: tuple[Candidate, ...] = (),
    reason: str | None = None,
    candidates: tuple[Candidate, ...] = (),
) -> SearchOutcome:
    span.set_attribute("retrieval.status", status)
    span.set_attribute("retrieval.hits", len(hits))
    span.set_attribute("retrieval.candidates", len(candidates))
    if candidates and candidates[0].rerank_score is not None:
        span.set_attribute("retrieval.top_score", candidates[0].rerank_score)
    if reason is not None:
        span.set_attribute("retrieval.reason", reason)
    return SearchOutcome(status=status, hits=hits, reason=reason, candidates=candidates)


def _valid_vector(vectors: Sequence[Sequence[float]]) -> bool:
    return len(vectors) == 1 and len(vectors[0]) == EMBEDDING_DIM


def _valid_scores(scores: Sequence[float], expected: int) -> bool:
    return len(scores) == expected and all(math.isfinite(s) and 0.0 <= s <= 1.0 for s in scores)


async def search(
    session: AsyncSession,
    query: str,
    *,
    embedder: Embedder,
    reranker: Reranker,
    now: datetime,
    params: RetrievalParams | None = None,
) -> SearchOutcome:
    """`ok` with hits, `no_match` (nothing retrieved, or the top score below the threshold), or
    `unavailable` with reason `embedder_unavailable` / `reranker_unavailable`. Read-only."""
    _require_aware(now)
    p = params or RetrievalParams()
    if not query.strip():
        return SearchOutcome(status="no_match", hits=(), reason=None, candidates=())

    with tracing.tracer("rag.retrieval").start_as_current_span("retrieval.search") as root:
        with tracing.tracer("rag.retrieval").start_as_current_span("retrieval.embed") as span:
            span.set_attribute("retrieval.embedding_model", embedder.model_id)
            try:
                vectors = await embedder.embed([query])
            except EmbedderUnavailable:  # the message may quote the text: not recorded
                vectors = []
            if not _valid_vector(vectors):
                span.set_attribute("retrieval.error", "embedder_unavailable")
                return _finish(root, "unavailable", reason="embedder_unavailable")

        with tracing.tracer("rag.retrieval").start_as_current_span("retrieval.dense") as span:
            dense_ids = await dense_candidates(session, vectors[0], now=now, k=p.dense_k)
            span.set_attribute("retrieval.k", p.dense_k)
            span.set_attribute("retrieval.count", len(dense_ids))

        with tracing.tracer("rag.retrieval").start_as_current_span("retrieval.fts") as span:
            fts_ids = await fts_candidates(session, query, now=now, k=p.fts_k)
            span.set_attribute("retrieval.k", p.fts_k)
            span.set_attribute("retrieval.count", len(fts_ids))

        with tracing.tracer("rag.retrieval").start_as_current_span("retrieval.fuse") as span:
            fused = rrf_fuse([dense_ids, fts_ids], [p.dense_weight, p.fts_weight], p.rrf_k)
            fused = fused[: p.rerank_k]
            span.set_attribute("retrieval.rrf_k", p.rrf_k)
            span.set_attribute("retrieval.count", len(fused))
            candidates = await _load(session, fused, dense_ids, fts_ids)
        if not candidates:
            return _finish(root, "no_match")

        with tracing.tracer("rag.retrieval").start_as_current_span("retrieval.rerank") as span:
            span.set_attribute("retrieval.rerank_model", reranker.model_id)
            span.set_attribute("retrieval.count", len(candidates))
            try:
                texts = [
                    rerank_text(c.title, c.section_path, section_text(c.content))
                    for c in candidates
                ]
                scores = await reranker.rerank(query, texts)
            except RerankerUnavailable:
                scores = []
            if not _valid_scores(scores, len(candidates)):
                span.set_attribute("retrieval.error", "reranker_unavailable")
                return _finish(root, "unavailable", reason="reranker_unavailable")

        by_id = {
            c.chunk_id: replace(c, rerank_score=float(s))
            for c, s in zip(candidates, scores, strict=True)
        }
        # Best first, ties by chunk id: the ranking before the gate.
        scored = tuple(sorted(by_id.values(), key=lambda c: (-(c.rerank_score or 0.0), c.chunk_id)))
        kept = apply_gate(
            [(c.chunk_id, c.rerank_score or 0.0) for c in scored],
            threshold=p.threshold,
            top_k=p.top_k,
        )
        hits = tuple(by_id[chunk_id] for chunk_id, _ in kept)
        root.set_attribute("retrieval.threshold", p.threshold)
        return _finish(root, "ok" if hits else "no_match", hits=hits, candidates=scored)


__all__ = [
    "MAX_FTS_TERMS",
    "MAX_TOP_K",
    "Candidate",
    "RetrievalParams",
    "SearchOutcome",
    "apply_gate",
    "dense_candidates",
    "fts_candidates",
    "fts_terms",
    "rrf_fuse",
    "search",
]
