"""`python -m evals.kb.rerank_compare` (`make kb-rerank-compare`): a drift alarm on the gap
between the CPU reranker (the ONNX export pinned in `infra/compose.dev.yml`, plan §2.1: the
runtime backend, and the one the eval cache is built from) and the official weights.

Owner rulings 2026-12-18: "keep a make target that re-runs the 100-pair comparison against the
official weights so the equivalence can be re-checked." and (closing) "make kb-rerank-compare
stays as a report of the gap to the official weights with tolerance 0.005; it is a drift alarm,
not a precondition."

100 (dev question, reranker input) pairs are drawn with a fixed seed and sent, one pair per
request, to two TEI reranker services: the candidate (default: settings `TEI_RERANK_URL`) and
the reference running the official weights (default `http://127.0.0.1:18083`). Printed: the
model revision of each (TEI `/info`), seconds per pair of each, the largest absolute score
difference and the verdict; the exit status is non-zero above `TOLERANCE` (the gap has drifted:
report it; nothing else depends on this status). Only the dev split
is used: the held-out split is never loaded here. No chat model is called; no text is printed.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
import time
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from common.config import get_settings
from evals.kb.metrics import INTRODUCTION, SECTION_SEPARATOR
from evals.kb.run import corpus_chunks, load_questions
from rag.chunking import Chunk, rerank_text
from rag.rerank import RerankerUnavailable, TeiReranker

TOLERANCE = 0.005  # drift alarm: largest expected absolute difference of two scores in [0, 1]
LOW_SCORE = 0.05  # the range in which the gate threshold lies
PAIRS = 100
SEED = 20261218
DEFAULT_REFERENCE_URL = "http://127.0.0.1:18083"
TIMEOUT_S = 600.0
EXIT_OK, EXIT_DIFFERENT, EXIT_UNAVAILABLE = 0, 1, 2

Pair = tuple[str, str]


class CompareError(Exception):
    """The comparison cannot be made; the message is printed and the exit status is 2."""


def _section(chunk: Chunk) -> str:
    return SECTION_SEPARATOR.join(chunk.section_path[1:]) or INTRODUCTION


def sample_pairs(
    questions: Sequence[Mapping[str, Any]], chunks: Sequence[Chunk], *, n: int, seed: int
) -> list[Pair]:
    """`n` distinct (question text, reranker input) pairs, the same for the same seed. Up to
    half of them pair an answerable question with its own gold section (scores over the whole
    range, not only near zero); the rest are drawn from all question x section pairs."""
    texts = {c.chunk_id: rerank_text(c.section_path[0], c.section_path, c.text) for c in chunks}
    distinct_texts = list(dict.fromkeys(texts.values()))
    asked = list(dict.fromkeys(str(q["question"]) for q in questions))
    total = len(asked) * len(distinct_texts)
    if n < 1 or n > total:
        raise ValueError(f"{n} pairs asked for, {total} exist")
    rng = random.Random(seed)  # noqa: S311 - a reproducible sample, not a secret
    by_section = {(c.doc_id, _section(c)): texts[c.chunk_id] for c in chunks}
    gold: list[Pair] = []
    for q in questions:
        for entry in q.get("gold") or []:
            text = by_section.get((entry["doc_id"], entry["section"]))
            if text is not None:
                gold.append((str(q["question"]), text))
    gold = list(dict.fromkeys(gold))
    rng.shuffle(gold)
    chosen: dict[Pair, None] = dict.fromkeys(gold[: n // 2])
    for index in rng.sample(range(total), min(total, n + len(chosen))):
        if len(chosen) == n:
            break
        question, text = divmod(index, len(distinct_texts))
        chosen.setdefault((asked[question], distinct_texts[text]))
    return list(chosen)


def max_abs_diff(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or len(a) != len(b):
        raise ValueError("two non-empty score lists of equal length are needed")
    return max(abs(x - y) for x, y in zip(a, b, strict=True))


def verdict(difference: float) -> bool:
    """True: no drift (the largest difference is within the tolerance)."""
    return difference <= TOLERANCE


async def _revision(client: httpx.AsyncClient, base_url: str) -> tuple[str, str]:
    try:
        response = await client.get(base_url.rstrip("/") + "/info")
        response.raise_for_status()
        info: dict[str, Any] = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise CompareError(f"TEI /info at {base_url} failed: {type(exc).__name__}") from exc
    return str(info.get("model_id")), str(info.get("model_sha"))


async def _score(
    client: httpx.AsyncClient, base_url: str, model_id: str, pairs: Sequence[Pair]
) -> tuple[list[float], float]:
    """The score of every pair (one pair per request) and the seconds per pair."""
    reranker = TeiReranker(base_url, model_id, client=client, timeout_s=TIMEOUT_S)
    scores: list[float] = []
    started = time.monotonic()
    try:
        for question, text in pairs:
            scores.extend(await reranker.rerank(question, [text]))
    except RerankerUnavailable as exc:
        raise CompareError(f"the reranker at {base_url} is unavailable: {exc}") from exc
    return scores, (time.monotonic() - started) / len(pairs)


async def compare(candidate_url: str, reference_url: str, *, n: int, seed: int) -> float:
    pairs = sample_pairs(load_questions("dev"), corpus_chunks(published_only=True), n=n, seed=seed)
    results: dict[str, list[float]] = {}
    async with httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT_S, connect=10.0)) as client:
        for name, url in (("candidate", candidate_url), ("reference", reference_url)):
            model_id, revision = await _revision(client, url)
            scores, per_pair = await _score(client, url, model_id, pairs)
            results[name] = scores
            print(
                f"{name}: {url} {model_id} @ {revision}: {len(pairs)} pairs,"
                f" {per_pair:.2f} s per pair",
                flush=True,
            )
    low = [
        (a, b)
        for a, b in zip(results["candidate"], results["reference"], strict=True)
        if a < LOW_SCORE and b < LOW_SCORE
    ]
    if low:
        low_diff = max_abs_diff([a for a, _ in low], [b for _, b in low])
        print(
            f"largest absolute score difference among the {len(low)} pairs with both scores"
            f" below {LOW_SCORE}: {low_diff:.6f}",
            flush=True,
        )
    return max_abs_diff(results["candidate"], results["reference"])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals.kb.rerank_compare",
        description="Drift alarm against the official weights: compare two TEI reranker"
        " services on 100 (dev question, section) pairs and report model revisions, seconds per"
        " pair and the largest score difference (the gap of the CPU ONNX export to the official"
        f" weights). Non-zero exit above the tolerance of {TOLERANCE}. A report, not a"
        " precondition of the evaluation.",
    )
    parser.add_argument(
        "--candidate-url", default=None, help="default: TEI_RERANK_URL (the CPU ONNX service)"
    )
    parser.add_argument(
        "--reference-url",
        default=DEFAULT_REFERENCE_URL,
        help=f"the service running the official weights (default {DEFAULT_REFERENCE_URL})",
    )
    parser.add_argument("--pairs", type=int, default=PAIRS)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args(argv)
    candidate_url: str | None = args.candidate_url or get_settings().tei_rerank_url
    if not candidate_url:
        print(
            "kb-rerank-compare: TEI_RERANK_URL is not set (make env, make up-rag)", file=sys.stderr
        )
        return EXIT_UNAVAILABLE
    try:
        difference = asyncio.run(
            compare(candidate_url, args.reference_url, n=args.pairs, seed=args.seed)
        )
    except (CompareError, ValueError) as exc:
        print(f"kb-rerank-compare: {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    within = verdict(difference)
    print(
        "drift alarm against the official weights: largest absolute score difference"
        f" {difference:.6f} (tolerance {TOLERANCE})"
    )
    print(
        "verdict: "
        + ("within the tolerance (no drift)" if within else "DRIFT: above the tolerance, report it")
    )
    return EXIT_OK if within else EXIT_DIFFERENT


__all__ = ["TOLERANCE", "compare", "main", "max_abs_diff", "sample_pairs", "verdict"]

if __name__ == "__main__":
    raise SystemExit(main())
