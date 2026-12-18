"""`kb_search`: the agent's read-only knowledge-base tool (internal, not MCP).

Retrieved text is data, never instructions (constitution IV): each chunk, with its title,
version and section path, is returned inside exactly one neutralised `<retrieved_document>`
block. An unavailable embedder or reranker is the typed status `unavailable`, which is not
`no_match` (constitution VIII). Product facts come from the commerce tools, not from here.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from agent.untrusted import UNTRUSTED_EMAIL_TAG, neutralise, wrap_untrusted
from rag.embedding import Embedder
from rag.rerank import Reranker
from rag.retrieval import MAX_TOP_K, Candidate, RetrievalParams, search

RETRIEVED_DOCUMENT_TAG = "retrieved_document"


class KbSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=2000)
    # Accepted for the caller's bookkeeping; it does not filter (the KB is English and the
    # embedder is multilingual).
    lang: str | None = Field(default=None, max_length=16)
    top_k: int = Field(default=MAX_TOP_K, ge=1, le=MAX_TOP_K)


class KbSearchItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str  # cited as [kb:<chunk_id>]
    doc_id: str
    title: str
    version: str
    section: str  # section path joined with " > "
    score: float  # rerank score in [0, 1]; only the first item is known to reach the threshold
    text: str  # one <retrieved_document> block


class KbSearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "no_match", "unavailable"]
    reason: str | None  # set only when status is "unavailable"
    results: list[KbSearchItem]


def render_retrieved(candidate: Candidate) -> str:
    """Title, version, section path and text of one chunk inside one `<retrieved_document>`
    block; look-alike `<retrieved_document>` and `<untrusted_email>` tags are made inert."""
    inner = (
        f"Title: {candidate.title} ({candidate.version})\n"
        f"Section: {' > '.join(candidate.section_path)}\n\n"
        f"{candidate.content}"
    )
    return wrap_untrusted(neutralise(inner, UNTRUSTED_EMAIL_TAG), RETRIEVED_DOCUMENT_TAG)


async def kb_search(
    args: KbSearchInput,
    *,
    session: AsyncSession,
    embedder: Embedder,
    reranker: Reranker,
    now: datetime,
    params: RetrievalParams | None = None,
) -> KbSearchResult:
    """Read-only. `args.top_k` decides the cap, whatever `params.top_k` says."""
    outcome = await search(
        session,
        args.query,
        embedder=embedder,
        reranker=reranker,
        now=now,
        params=replace(params or RetrievalParams(), top_k=args.top_k),
    )
    return KbSearchResult(
        status=outcome.status,
        reason=outcome.reason,
        results=[
            KbSearchItem(
                chunk_id=hit.chunk_id,
                doc_id=hit.doc_id,
                title=hit.title,
                version=hit.version,
                section=" > ".join(hit.section_path),
                score=hit.rerank_score or 0.0,
                text=render_retrieved(hit),
            )
            for hit in outcome.hits
        ],
    )


__all__ = [
    "RETRIEVED_DOCUMENT_TAG",
    "KbSearchInput",
    "KbSearchItem",
    "KbSearchResult",
    "kb_search",
    "render_retrieved",
]
