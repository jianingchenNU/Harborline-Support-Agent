"""KB retrieval evaluation (M4.4): one split through `kb_search`, corpus statistics, the
Markdown report, and a rolled-back database transaction holding the ingested `kb/`.

Metrics are computed on kb_search's final output (after the gate on the top score and the cap
of 6); the ranking before the gate (`QuestionResult.ranked`) is read from `rag.retrieval.search`
for the ungated rows. An `unavailable` result is raised, never counted as an abstention; a
cache miss propagates.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agent.tools.kb_search import KbSearchInput, kb_search
from common.config import get_settings
from common.db import create_engine
from evals.kb.metrics import (
    GATES,
    ORIGINAL_ABSTENTION_GATE,
    QuestionResult,
    gate_failures,
    gold_chunk_ids,
    original_abstention_gate_met,
)
from rag.chunking import Chunk, chunk_document
from rag.documents import load_directory
from rag.embedding import Embedder
from rag.ingest import ingest_documents
from rag.rerank import Reranker
from rag.retrieval import RetrievalParams, search

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
KB_DIR = REPO_ROOT / "kb"
CACHE_DIR = HERE / "cache"
QUESTIONS_DIR = HERE / "questions"
RESULTS_TEST_PATH = HERE / "results" / "test.json"
REPORTS_DIR = REPO_ROOT / "evals" / "reports"
SPLITS = ("dev", "test")
# The instant at which document validity is judged in every eval run, so that the cache
# builder, the tuning and every later replay select the same chunks.
EVAL_NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)

Factory = async_sessionmaker[AsyncSession]


class KbEvalUnavailable(RuntimeError):
    """kb_search answered `unavailable` during an evaluation."""


def load_questions(split: str) -> list[dict[str, Any]]:
    if split not in SPLITS:
        raise ValueError(f"unknown split {split!r}")
    lines = (QUESTIONS_DIR / f"{split}.jsonl").read_text("utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def corpus_chunks(kb_dir: Path = KB_DIR, *, published_only: bool = False) -> list[Chunk]:
    docs = load_directory(kb_dir)
    if published_only:
        docs = [d for d in docs if d.status == "published"]
    return [c for d in docs for c in chunk_document(d)]


def corpus_stats(kb_dir: Path = KB_DIR, cache_dir: Path = CACHE_DIR) -> dict[str, int]:
    """Size of the published corpus. `tokens_measured` is what the cache builder counted with
    the embedding model's tokenizer (TEI `/tokenize`), read from the cache's `meta.json`."""
    docs = load_directory(kb_dir)
    chunks = corpus_chunks(kb_dir, published_only=True)
    meta: dict[str, Any] = json.loads((cache_dir / "meta.json").read_text("utf-8"))
    measured = meta.get("tokens_measured")
    if not isinstance(measured, int):
        raise ValueError(f"{cache_dir}/meta.json has no tokens_measured: run `make kb-cache`")
    return {
        "documents": sum(1 for d in docs if d.status == "published"),
        "superseded_documents": sum(1 for d in docs if d.status == "superseded"),
        "sections": len(chunks),
        "tokens_estimated": sum(c.token_estimate for c in chunks),
        "tokens_measured": measured,
    }


async def evaluate_split(
    session: AsyncSession,
    split: str,
    *,
    embedder: Embedder,
    reranker: Reranker,
    params: RetrievalParams,
    now: datetime,
    kb_dir: Path = KB_DIR,
) -> list[QuestionResult]:
    """Every question of the split through `kb_search` (cap `params.top_k`), in file order.
    `ranked` is every reranked candidate before the gate, from the same `search` call that
    kb_search makes. The KB must already be ingested in `session`'s database."""
    chunks = corpus_chunks(kb_dir, published_only=True)
    out: list[QuestionResult] = []
    for q in load_questions(split):
        res = await kb_search(
            KbSearchInput(query=q["question"], top_k=params.top_k),
            session=session,
            embedder=embedder,
            reranker=reranker,
            now=now,
            params=params,
        )
        if res.status == "unavailable":
            raise KbEvalUnavailable(
                f"kb_search was unavailable for question {q['id']} ({res.reason}): an outage is"
                " not an abstention"
            )
        outcome = await search(
            session, q["question"], embedder=embedder, reranker=reranker, now=now, params=params
        )
        returned = tuple(item.chunk_id for item in res.results)
        ranked = tuple(c.chunk_id for c in outcome.candidates)
        if outcome.status != res.status or returned != tuple(c.chunk_id for c in outcome.hits):
            raise RuntimeError(f"kb_search and search disagree for question {q['id']}")
        out.append(
            QuestionResult(
                id=q["id"],
                lang=q["lang"],
                typo=bool(q["typo"]),
                answerable=bool(q["answerable"]),
                near_miss=bool(q["near_miss"]),
                status=res.status,
                returned=returned,
                ranked=ranked,
                gold=gold_chunk_ids(q["gold"], chunks),
            )
        )
    return out


@asynccontextmanager
async def rolled_back_kb(
    embedder: Embedder, *, kb_dir: Path = KB_DIR, database_url: str | None = None
) -> AsyncIterator[Factory]:
    """A session factory on ONE connection-level transaction in which the kb tables hold
    exactly `kb_dir`, embedded by `embedder`. The transaction is ALWAYS rolled back: an
    evaluation never changes the database (rows of a real `make kb-ingest` stay as they are).
    Keep it short: the transaction holds locks on the kb rows while it is open."""
    url = database_url or get_settings().database_url.get_secret_value()
    engine = create_engine(url)
    conn = await engine.connect()
    trans = await conn.begin()
    try:
        factory = async_sessionmaker(
            bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        async with factory() as session:
            await session.execute(text("DELETE FROM app.kb_documents"))  # cascades to chunks
            await ingest_documents(session, load_directory(kb_dir), embedder)
            await session.commit()  # releases a savepoint only
        yield factory
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


# --- report ---------------------------------------------------------------------------------

_COLUMNS = (
    ("recall@1", "recall@1"),
    ("recall@3", "recall@3"),
    ("recall@6", "recall@6"),
    ("mrr@6", "MRR@6"),
    ("abstention_out_of_domain", "abstention out-of-domain"),
    ("abstention_near_miss", "abstention near-miss (no gate)"),
    ("abstention", "abstention overall"),
    ("false_abstention", "false abstention"),
    ("ungated@1", "ungated@1"),
    ("ungated@3", "ungated@3"),
    ("ungated@6", "ungated@6"),
)
_TABLE_NOTE = (
    "recall@k and MRR@6 are on kb_search's final output (after the gate). ungated@k is the"
    " ranking before any threshold: the correct section among the first k reranked candidates."
    " The gate's own accuracy: abstention on unanswerable questions, shown separately for the"
    " out-of-domain questions (unanswerable and not a near-miss), for the near-miss questions"
    " (no gate) and overall, and false abstention on answerable questions."
)
_M6_NOTE = (
    "Near-miss questions (on-topic, not answered by the KB) are reported at M4 with no gate:"
    " similarity can tell whether a section is about the question, not whether it answers it,"
    " so they are decided end to end in M6 by the grounding guard. The M6 gate is end-to-end"
    " abstention ≥ 0.90 on all unanswerable questions of the KB test split (out-of-domain and"
    " near-miss), with the false abstention on answerable questions reported."
)
_NO_MARGIN_NOTE = (
    "The dev numbers sit at the gate levels with no margin, so the test result may fall on"
    " either side."
)
_M6_FOLLOW_UP = (
    "the M6 end-to-end gate (end-to-end abstention ≥ 0.90 on all unanswerable questions of the"
    " KB test split, measured on the full pipeline with the grounding guard)"
)
_GATE_LABELS = {
    "recall@6": "recall@6 on answerable questions",
    "mrr@6": "MRR@6 on answerable questions",
    "abstention_out_of_domain": "abstention on out-of-domain questions",
}
_FLOOR_LABELS = {
    "recall@6": "recall@6",
    "mrr@6": "MRR@6",
    "abstention_out_of_domain": "out-of-domain abstention",
}


def _number(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.3f}"


def _threshold(value: Any) -> str:
    return f"{float(value):.6g}"


def _table(breakdown: Mapping[str, Mapping[str, Any]]) -> list[str]:
    lines = [
        "| group | answerable | unanswerable | " + " | ".join(h for _, h in _COLUMNS) + " |",
        "|---|---|---|" + "---|" * len(_COLUMNS),
    ]
    for group, row in breakdown.items():
        cells = " | ".join(_number(row.get(key)) for key, _ in _COLUMNS)
        lines.append(f"| {group} | {row['n_answerable']} | {row['n_unanswerable']} | {cells} |")
    return lines


def _ids(breakdown: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Ids only, never question text."""
    missed: tuple[str, ...] = tuple(getattr(breakdown, "missed", ()))
    answered: tuple[str, ...] = tuple(getattr(breakdown, "answered", ()))
    lines: list[str] = []
    if missed:
        lines.append(f"- answerable, no gold section among the returned ({len(missed)}): ")
        lines[-1] += ", ".join(missed)
    if answered:
        lines.append(f"- unanswerable, but something was returned ({len(answered)}): ")
        lines[-1] += ", ".join(answered)
    return lines


def render_report(
    split: Mapping[str, Mapping[str, Mapping[str, Any]]],
    corpus: Mapping[str, int],
    params: RetrievalParams,
    meta: Mapping[str, Any],
    *,
    tuning: Mapping[str, Any] | None = None,
) -> str:
    """The Markdown report. `split` maps "test" and/or "dev" to a breakdown; the M4 gates
    (recall@6, MRR@6, abstention on out-of-domain questions) apply to the overall ("all") row
    of the test split only; its near-miss abstention is shown with "no gate" and its overall
    abstention with the label "original gate, not met" when below 0.90. A gate below its level
    has the verdict FAIL in the gate table and a line "not met, as measured" under it that
    names the M6 end-to-end gate as the follow-up. `tuning` holds `threshold_interval` (lower
    edge, upper edge) and `dev_top_scores_within_factor_1_25` as in params.json, and
    `dev_floors` and `dev_out_of_domain_abstention` when recorded."""
    tuning_rows: list[str] = []
    if tuning is not None:
        lo, hi = tuning["threshold_interval"]
        floors: dict[str, Any] = dict(tuning.get("dev_floors") or {})
        if tuning.get("dev_out_of_domain_abstention") is not None:
            floors["abstention_out_of_domain"] = tuning["dev_out_of_domain_abstention"]
        if floors:
            stated = ", ".join(
                f"{_FLOOR_LABELS.get(key, key)} ≥ {float(value):.2f}"
                for key, value in floors.items()
            )
            tuning_rows.append(f"| dev floors (the gate levels, no extra margin) | {stated} |")
        tuning_rows += [
            f"| lower edge of the interval (lowest threshold at which dev out-of-domain"
            f" abstention is ≥ 0.90; excluded) | {_threshold(lo)} |",
            f"| upper edge of the interval (highest threshold with dev recall@6 ≥ 0.90 and dev"
            f" MRR@6 ≥ 0.70) | {_threshold(hi)} |",
            f"| dev top scores within a factor of 1.25 of the threshold |"
            f" {tuning['dev_top_scores_within_factor_1_25']} |",
        ]
    lines = [
        "# KB retrieval evaluation",
        "",
        "Replayed from the committed cache (`evals/kb/cache`): no TEI and no chat model is"
        " called. Metrics are computed on kb_search's final output: the threshold decides"
        " answer-or-abstain on the top rerank score, then the top 6 are returned.",
        "",
        "## Corpus size",
        "",
        "| | |",
        "|---|---|",
        f"| documents (published) | {corpus['documents']} |",
        f"| superseded documents (ingested, never retrieved) | {corpus['superseded_documents']} |",
        f"| sections (one section is one chunk) | {corpus['sections']} |",
        f"| tokens, measured with the embedding model's tokenizer | {corpus['tokens_measured']} |",
        f"| tokens, estimated by the chunker | {corpus['tokens_estimated']} |",
        "",
        "## Parameters",
        "",
        "The parameters were tuned on dev only and frozen before the single run of the held-out"
        " split. The fusion parameters were chosen by the ungated ranking; the threshold is the"
        " geometric mean of the two edges of an interval: the lower edge is the lowest threshold"
        " at which dev out-of-domain abstention is ≥ 0.90, the upper edge the highest threshold"
        " with dev recall@6 ≥ 0.90 and dev MRR@6 ≥ 0.70 on the answerable questions (the gate"
        " levels; no extra margin). It is therefore no dev score. " + _NO_MARGIN_NOTE,
        "",
        "| parameter | value |",
        "|---|---|",
        f"| dense_k / fts_k | {params.dense_k} / {params.fts_k} |",
        f"| rrf_k | {params.rrf_k} |",
        f"| dense_weight / fts_weight | {params.dense_weight} / {params.fts_weight} |",
        f"| rerank_k | {params.rerank_k} |",
        f"| threshold (gate on the top rerank score; geometric mean of the two edges) |"
        f" {_threshold(params.threshold)} |",
        *tuning_rows,
        f"| top_k | {params.top_k} |",
        f"| embedding model | {meta.get('embedding_model')} @ {meta.get('embedding_revision')} |",
        f"| rerank model | {meta.get('rerank_model')} @ {meta.get('rerank_revision')} |",
        f"| cache built at | {meta.get('built_at')} |",
        "",
        "## Test split (gated on the overall row)",
        "",
    ]
    test = split.get("test")
    if test is None:
        lines += ["Not run yet: the held-out split is run once, after the parameters are frozen."]
    else:
        row = test["all"]
        failures = gate_failures(row)
        failed = {f.split(":", 1)[0] for f in failures}
        lines += ["| metric | measured | gate | verdict |", "|---|---|---|---|"]
        counts = {
            "recall@6": row.get("n_answerable"),
            "mrr@6": row.get("n_answerable"),
            "abstention_out_of_domain": row.get("n_out_of_domain"),
        }
        for metric, gate in GATES.items():
            verdict = "FAIL" if metric in failed else "PASS"
            lines.append(
                f"| {_GATE_LABELS[metric]}, n = {counts[metric]} | {_number(row.get(metric))} |"
                f" ≥ {gate:.2f} | {verdict} |"
            )
        original = (
            "reported; the original gate is met"
            if original_abstention_gate_met(row)
            else "original gate, not met"
        )
        lines += [
            f"| abstention on near-miss questions, n = {row.get('n_near_miss')} |"
            f" {_number(row.get('abstention_near_miss'))} | no gate | reported |",
            f"| abstention on all unanswerable questions, n = {row.get('n_unanswerable')} |"
            f" {_number(row.get('abstention'))} |"
            f" ≥ {ORIGINAL_ABSTENTION_GATE:.2f} before the ruling of 2026-12-18 | {original} |",
            "",
            *(
                f"- {_GATE_LABELS[metric]}: not met, as measured ({_number(row.get(metric))}"
                f" against ≥ {gate:.2f}). The result is committed as measured, with no retuning"
                f" and no second run; the follow-up is {_M6_FOLLOW_UP}."
                for metric, gate in GATES.items()
                if metric in failed
            ),
            *([""] if failed else []),
            _M6_NOTE,
        ]
        lines += ["", _TABLE_NOTE, "", *_table(test)]
        ids = _ids(test)
        if ids:
            lines += ["", "Question ids:", *ids]
    dev = split.get("dev")
    if dev is not None:
        lines += ["", "## Dev split (reported, not gated)", "", _TABLE_NOTE, "", *_table(dev)]
        ids = _ids(dev)
        if ids:
            lines += ["", "Question ids:", *ids]
    return "\n".join(lines) + "\n"


__all__ = [
    "CACHE_DIR",
    "EVAL_NOW",
    "KB_DIR",
    "REPORTS_DIR",
    "RESULTS_TEST_PATH",
    "Factory",
    "KbEvalUnavailable",
    "corpus_chunks",
    "corpus_stats",
    "evaluate_split",
    "load_questions",
    "render_report",
    "rolled_back_kb",
]
