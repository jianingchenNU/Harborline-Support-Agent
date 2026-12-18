"""`python -m evals.kb.build_cache --phase embed|dev|test|all`: fill the KB eval cache from the
live TEI services (M4.4; `make kb-cache`). The only M4.4 program that needs TEI; it calls no
chat model. Model revisions, image and flags are read from TEI `/info`, never hard-coded.

- `embed`: embeddings of every chunk of `kb/` (published and superseded), of every dev and
  test question and of the scenario queries. Every text is also counted with TEI `/tokenize`:
  the run fails, naming ids only, when one is over the input limit.
- `dev`: for every dev question the union of the dense top-30 and the full-text top-30 is
  reranked and stored, so that tuning on dev never needs TEI again.
- `test`: needs `params.json`; for every test question and scenario query the fused
  top-`rerank_k` candidates under the frozen parameters are reranked and stored.
- `all`: embed, dev, and test when `params.json` exists.

A rerank score is keyed on the text the reranker receives (`rag.chunking.rerank_text`: "title —
section", blank line, section text), not on the chunk content with its context header. After a
rerank phase the scores that no current question/chunk pair needs (the dev unions, and the
test and scenario candidates when `params.json` exists) are dropped, so stale scores do not
stay in the committed cache; `--no-prune` keeps them, and a run with `--limit` never prunes.

Reranking on CPU is slow (seconds per pair), so the rerank phases are resumable: a pair whose
score is in the cache is skipped, requests are small, and the cache is saved after every
question. The candidates are computed first, in one short rolled-back transaction; no database
transaction is open while TEI works. Progress lines carry ids and counts, never text.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from common.config import Settings, get_settings
from evals.kb.cache import (
    MAX_CACHE_BYTES,
    CachedEmbedder,
    KbCache,
    RecordingEmbedder,
    RecordingReranker,
)
from evals.kb.params import PARAMS_PATH, load_params
from evals.kb.run import CACHE_DIR, EVAL_NOW, corpus_chunks, load_questions, rolled_back_kb
from evals.kb.scenarios import SCENARIO_QUERIES
from rag.chunking import rerank_text
from rag.embedding import EmbedderUnavailable, TeiEmbedder
from rag.rerank import RerankerUnavailable, TeiReranker
from rag.retrieval import RetrievalParams, dense_candidates, fts_candidates, rrf_fuse

PHASES = ("embed", "dev", "test", "all")
UNION_K = 30  # dense and full-text candidates stored per dev question (the grid's dense_k/fts_k)
RERANK_REQUEST_TEXTS = 8  # texts per /rerank request
RERANK_TIMEOUT_S = 600.0
TOKENIZE_BATCH = 16
INFO_IMAGE_KEYS = ("version", "docker_label", "sha")
INFO_FLAG_KEYS = (
    "max_input_length",
    "max_batch_tokens",
    "max_batch_requests",
    "max_client_batch_size",
    "max_concurrent_requests",
    "auto_truncate",
    "model_dtype",
)


class BuildError(Exception):
    """The build cannot go on; the message is printed and the exit status is non-zero."""


@dataclass(frozen=True, slots=True)
class Item:
    """A text to embed, or a query to rerank against `texts`. `ident` is what is printed."""

    ident: str
    text: str


@dataclass(frozen=True, slots=True)
class Tei:
    embed_url: str
    rerank_url: str
    embed_info: Mapping[str, Any]
    rerank_info: Mapping[str, Any]


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


async def _info(client: httpx.AsyncClient, base_url: str, expected_model: str) -> dict[str, Any]:
    try:
        response = await client.get(base_url.rstrip("/") + "/info")
        response.raise_for_status()
        info: dict[str, Any] = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise BuildError(f"TEI /info at {base_url} failed: {type(exc).__name__}") from exc
    if info.get("model_id") != expected_model:
        raise BuildError(
            f"TEI at {base_url} serves {info.get('model_id')!r}, the settings say"
            f" {expected_model!r}"
        )
    if not info.get("model_sha"):
        raise BuildError(f"TEI at {base_url} reports no model_sha")
    return info


async def _connect(client: httpx.AsyncClient, settings: Settings) -> Tei:
    if not settings.tei_embed_url or not settings.tei_rerank_url:
        raise BuildError("TEI_EMBED_URL / TEI_RERANK_URL are not set (make env, make up-rag)")
    return Tei(
        embed_url=settings.tei_embed_url,
        rerank_url=settings.tei_rerank_url,
        embed_info=await _info(client, settings.tei_embed_url, settings.embedding_model),
        rerank_info=await _info(client, settings.tei_rerank_url, settings.rerank_model),
    )


async def _token_counts(client: httpx.AsyncClient, base_url: str, texts: list[str]) -> list[int]:
    """Tokens per text, special tokens included (what the input limit counts)."""
    out: list[int] = []
    for start in range(0, len(texts), TOKENIZE_BATCH):
        batch = texts[start : start + TOKENIZE_BATCH]
        try:
            response = await client.post(
                base_url.rstrip("/") + "/tokenize",
                json={"inputs": batch, "add_special_tokens": True},
            )
            response.raise_for_status()
            rows: list[list[Any]] = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise BuildError(f"TEI /tokenize failed: {type(exc).__name__}") from exc
        if len(rows) != len(batch):
            raise BuildError("TEI /tokenize did not return one row per text")
        out.extend(len(row) for row in rows)
    return out


def _question_items(split: str) -> list[Item]:
    return [Item(q["id"], q["question"]) for q in load_questions(split)]


def _scenario_items() -> list[Item]:
    return [Item(f"scenario:{name}", text) for name, text in SCENARIO_QUERIES.items()]


def _open_cache(cache_dir: Path, tei: Tei, *, create: bool) -> KbCache:
    """The cache of `cache_dir` for the models TEI serves now. Another model or revision means
    other keys: `embed` then starts an empty cache, the rerank phases refuse."""
    models = (
        str(tei.embed_info["model_id"]),
        str(tei.embed_info["model_sha"]),
        str(tei.rerank_info["model_id"]),
        str(tei.rerank_info["model_sha"]),
    )
    cache: KbCache | None = None
    if (cache_dir / "meta.json").is_file():
        cache = KbCache.load(cache_dir)
        stored = (
            cache.embedding_model,
            cache.embedding_revision,
            cache.rerank_model,
            cache.rerank_revision,
        )
        if stored != models:
            if not create:
                raise BuildError(
                    f"the cache in {cache_dir} was built for {stored}, TEI serves {models}:"
                    " run --phase embed first (this starts a new cache)"
                )
            print(f"models changed ({stored} -> {models}): starting an empty cache")
            cache = None
    if cache is None:
        if not create:
            raise BuildError(f"no cache in {cache_dir}: run --phase embed first")
        cache = KbCache.empty(*models)
    cache.tei_image = {
        "embed": {k: tei.embed_info.get(k) for k in INFO_IMAGE_KEYS},
        "rerank": {k: tei.rerank_info.get(k) for k in INFO_IMAGE_KEYS},
    }
    cache.tei_flags = {
        "embed": {k: tei.embed_info.get(k) for k in INFO_FLAG_KEYS},
        "rerank": {k: tei.rerank_info.get(k) for k in INFO_FLAG_KEYS},
    }
    cache.built_at = _utc_now()
    return cache


def _save(cache: KbCache, cache_dir: Path) -> int:
    cache.save(cache_dir)
    size = cache.size_bytes(cache_dir)
    if size > MAX_CACHE_BYTES:
        raise BuildError(f"the cache is {size} bytes, over the limit of {MAX_CACHE_BYTES}")
    return size


# --- embed ----------------------------------------------------------------------------------


async def phase_embed(client: httpx.AsyncClient, tei: Tei, cache_dir: Path) -> None:
    cache = _open_cache(cache_dir, tei, create=True)
    chunks = corpus_chunks()
    published = {c.chunk_id for c in corpus_chunks(published_only=True)}
    chunk_items = [Item(c.chunk_id, c.content) for c in chunks]
    query_items = [*_question_items("dev"), *_question_items("test"), *_scenario_items()]
    items = [*chunk_items, *query_items]

    counts = await _token_counts(client, tei.embed_url, [i.text for i in items])
    tokens = {item.ident: n for item, n in zip(items, counts, strict=True)}
    embed_limit = int(tei.embed_info["max_input_length"])
    rerank_limit = int(tei.rerank_info["max_input_length"])
    over = sorted(ident for ident, n in tokens.items() if n > embed_limit)
    if over:
        raise BuildError(
            f"{len(over)} text(s) are over the embedder's input limit of {embed_limit} tokens:"
            f" {', '.join(over)}"
        )
    big_chunk = max(chunk_items, key=lambda i: tokens[i.ident])
    big_query = max(query_items, key=lambda i: tokens[i.ident])
    # A reranker input is "<s> query </s></s> text </s>": the two counts added up.
    worst_pair = tokens[big_chunk.ident] + tokens[big_query.ident]
    if worst_pair > rerank_limit:
        raise BuildError(
            f"{big_query.ident} with {big_chunk.ident} is {worst_pair} tokens, over the"
            f" reranker's input limit of {rerank_limit}"
        )

    embedder = TeiEmbedder(tei.embed_url, str(tei.embed_info["model_id"]), client=client)
    missing = [t for t in dict.fromkeys(i.text for i in items) if not cache.has_embedding(t)]
    started = time.monotonic()
    try:
        await RecordingEmbedder(embedder, cache).embed(missing)
    except EmbedderUnavailable as exc:
        raise BuildError(f"the embedder is unavailable: {type(exc).__name__}") from exc
    cache.tokens_measured = sum(tokens[c.chunk_id] for c in chunks if c.chunk_id in published)
    size = _save(cache, cache_dir)
    print(
        f"embed: {len(items)} texts ({len(chunk_items)} chunks, {len(query_items)} queries),"
        f" {len(missing)} new in {time.monotonic() - started:.1f} s;"
        f" cache holds {cache.n_embeddings} embeddings, {size} bytes"
    )
    print(
        f"embed: tokens_measured {cache.tokens_measured} over {len(published)} published"
        f" chunks; largest chunk {big_chunk.ident} = {tokens[big_chunk.ident]} tokens;"
        f" largest query {big_query.ident} = {tokens[big_query.ident]} tokens;"
        f" limits: embed {embed_limit}, rerank {rerank_limit}"
    )


# --- rerank phases --------------------------------------------------------------------------


async def _plan(
    cache: KbCache, queries: Sequence[Item], params: RetrievalParams | None
) -> list[tuple[Item, list[str]]]:
    """Per query the chunk ids to rerank: with `params` the fused top-`rerank_k` (what `search`
    reranks), without them the union of the dense and the full-text top-`UNION_K`. Runs the
    real branch queries on the KB ingested with the cached embeddings; rolled back."""
    out: list[tuple[Item, list[str]]] = []
    async with rolled_back_kb(CachedEmbedder(cache)) as factory, factory() as session:
        for item in queries:
            vector = cache.get_embedding(item.text)
            dense_ids = await dense_candidates(
                session, vector, now=EVAL_NOW, k=params.dense_k if params else UNION_K
            )
            fts_ids = await fts_candidates(
                session, item.text, now=EVAL_NOW, k=params.fts_k if params else UNION_K
            )
            if params is None:
                ids = list(dict.fromkeys([*dense_ids, *fts_ids]))
            else:
                fused = rrf_fuse(
                    [dense_ids, fts_ids], [params.dense_weight, params.fts_weight], params.rrf_k
                )
                ids = [chunk_id for chunk_id, _ in fused[: params.rerank_k]]
            out.append((item, ids))
    return out


def _rerank_texts() -> dict[str, str]:
    """chunk id -> what the reranker receives for it (the first path element is the title)."""
    return {
        c.chunk_id: rerank_text(c.section_path[0], c.section_path, c.text) for c in corpus_chunks()
    }


async def prune(cache_dir: Path, tei: Tei) -> None:
    """Drop the rerank scores no current pair needs: kept are the dev unions and, when
    `params.json` exists, the fused candidates of the test questions and scenario queries."""
    cache = _open_cache(cache_dir, tei, create=False)
    content = _rerank_texts()
    plan = await _plan(cache, _question_items("dev"), None)
    if PARAMS_PATH.is_file():
        plan += await _plan(cache, [*_question_items("test"), *_scenario_items()], load_params())
    dropped = cache.prune_rerank((item.text, content[i]) for item, ids in plan for i in ids)
    size = _save(cache, cache_dir)
    print(f"prune: {dropped} stale scores dropped; cache holds {cache.n_rerank}, {size} bytes")


async def phase_rerank(
    client: httpx.AsyncClient,
    tei: Tei,
    cache_dir: Path,
    *,
    phase: str,
    queries: Sequence[Item],
    params: RetrievalParams | None,
) -> None:
    cache = _open_cache(cache_dir, tei, create=False)
    content = _rerank_texts()
    plan = await _plan(cache, queries, params)
    reranker = RecordingReranker(
        TeiReranker(
            tei.rerank_url,
            str(tei.rerank_info["model_id"]),
            client=client,
            timeout_s=RERANK_TIMEOUT_S,
        ),
        cache,
    )
    total_new, total_seconds = 0, 0.0
    for number, (item, ids) in enumerate(plan, start=1):
        texts = [content[i] for i in ids]
        missing = [t for t in texts if not cache.has_rerank(item.text, t)]
        started = time.monotonic()
        try:
            for start in range(0, len(missing), RERANK_REQUEST_TEXTS):
                await reranker.rerank(item.text, missing[start : start + RERANK_REQUEST_TEXTS])
        except RerankerUnavailable as exc:
            _save(cache, cache_dir)  # what was scored is kept: the next run resumes here
            raise BuildError(
                f"the reranker became unavailable at {item.ident} ({exc}); progress is saved,"
                " run the same command again"
            ) from exc
        elapsed = time.monotonic() - started
        if missing:
            _save(cache, cache_dir)
        total_new += len(missing)
        total_seconds += elapsed
        print(
            f"{phase} {number}/{len(plan)} {item.ident}: {len(texts)} pairs,"
            f" {len(missing)} new, {elapsed:.1f} s",
            flush=True,
        )
    size = _save(cache, cache_dir)
    per_pair = f"{total_seconds / total_new:.2f} s per pair" if total_new else "nothing new"
    print(
        f"{phase}: {len(plan)} queries, {total_new} new pairs in {total_seconds:.1f} s"
        f" ({per_pair}); cache holds {cache.n_rerank} scores, {size} bytes"
    )


async def build(
    phase: str, cache_dir: Path, limit: int | None, settings: Settings, *, do_prune: bool = True
) -> None:
    timeout = httpx.Timeout(RERANK_TIMEOUT_S, connect=10.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        tei = await _connect(client, settings)
        if phase in ("embed", "all"):
            await phase_embed(client, tei, cache_dir)
        if phase in ("dev", "all"):
            queries = _question_items("dev")[:limit]
            await phase_rerank(client, tei, cache_dir, phase="dev", queries=queries, params=None)
        if phase in ("test", "all"):
            if not PARAMS_PATH.is_file():
                if phase == "test":
                    raise BuildError(
                        f"{PARAMS_PATH} is missing: tune on dev first (python -m evals.kb.tune)"
                    )
                print("test: skipped, no params.json yet (python -m evals.kb.tune, then again)")
            else:
                queries = [*_question_items("test"), *_scenario_items()][:limit]
                await phase_rerank(
                    client, tei, cache_dir, phase="test", queries=queries, params=load_params()
                )
        if phase != "embed" and do_prune and limit is None:
            await prune(cache_dir, tei)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals.kb.build_cache",
        description="Fill the KB eval cache (embeddings, rerank scores) from the live TEI"
        " services. Resumable: what is in the cache is not computed again.",
    )
    parser.add_argument("--phase", choices=PHASES, required=True)
    parser.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    parser.add_argument(
        "--limit", type=int, default=None, help="rerank phases: only the first N queries"
    )
    parser.add_argument(
        "--no-prune",
        action="store_true",
        help="rerank phases: keep the scores that no current question/chunk pair needs",
    )
    args = parser.parse_args(argv)
    limit: int | None = args.limit
    if limit is not None and limit < 1:
        parser.error("--limit must be at least 1")
    try:
        asyncio.run(
            build(args.phase, args.cache_dir, limit, get_settings(), do_prune=not args.no_prune)
        )
    except BuildError as exc:
        print(f"kb-cache: {exc}", file=sys.stderr)
        return 1
    return 0


__all__ = ["main"]

if __name__ == "__main__":
    raise SystemExit(main())
