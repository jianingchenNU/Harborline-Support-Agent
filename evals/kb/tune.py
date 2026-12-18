"""Choose the retrieval parameters on the DEV split only (M4.4) and write `params.json`.

Owner decision: "Eval method: dev/test split, tune on dev only, numbers/thresholds on test."
The CLI needs the cache (`--phase embed` and `--phase dev` of the builder) and Postgres; it
calls neither TEI nor a chat model, never reads the held-out split, and refuses to run once the
held-out split has been run (`evals/kb/results/test.json` exists): the parameters are frozen.

Owner ruling 2026-12-18 (second): "Similarity can tell whether a section is about the question,
not whether it answers it. So the two kinds of unanswerable question get different
requirements: out-of-domain (not near_miss): retrieval must refuse them. Gate: abstention ≥ 0.90
on this subset. near-miss: reported at M4, no gate. Deciding them needs reading comprehension,
which is the M6 grounding guard's job." and "No second signal".

Owner ruling 2026-12-18 (the last change; it corrects an inconsistency: "the gate asks for 0.90
of out-of-domain questions refused; my threshold rule demanded all of them on dev"): "Threshold
rule, final: lower edge = the lowest threshold at which dev out-of-domain abstention is ≥ 0.90;
upper edge = the highest threshold with dev recall@6 ≥ 0.90 and dev MRR@6 ≥ 0.70 (the gate
levels; no extra margin); threshold = geometric mean of the two edges. Report both edges and the
dev scores within a factor of 1.25 of the chosen value." The dev numbers sit at the gate levels
with no margin, so the test result may fall on either side.

Method:

1. Fusion (`choose_fusion`): over `rrf_k` x (`dense_weight`, `fts_weight`) the setting with the
   highest ungated@6 on dev (the correct section among the first 6 reranked candidates, before
   any threshold); ties by ungated@1, then the smallest `rrf_k`, then the weights ascending.
2. Threshold: the gate is on the TOP rerank score of a question, so per question four facts
   matter (`DevFact`). `threshold_interval` gives `(lower, upper)`: exactly the thresholds with
   `lower < t <= upper` refuse at least 0.90 of the out-of-domain dev questions
   (`DEV_OUT_OF_DOMAIN_ABSTENTION`) and keep the two dev floors (`DEV_FLOORS`); near-miss
   questions take no part. With n out-of-domain questions, m = n - ceil(0.9 n) of them may
   answer, so the lower edge is the (m+1)-th highest out-of-domain top score (a top score equal
   to the threshold answers). `pick_threshold` is the geometric mean `sqrt(lower * upper)`,
   strictly inside the interval, so it is no dev score; `crowding` counts the dev top scores
   within a factor of 1.25 of it.
3. No interval (`NoThresholdInterval`: lower >= upper, or no threshold keeps the floors) or a
   lower edge of 0.0 (`NoGeometricMean`: the rule gives no value): the CLI prints both edges,
   exits non-zero and writes nothing (and without `params.json` the test split cannot be run).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.kb.cache import CachedEmbedder, CachedReranker, KbCache
from evals.kb.metrics import (
    QuestionResult,
    breakdown,
    gold_chunk_ids,
    ungated_rank,
)
from evals.kb.params import PARAMS_PATH
from evals.kb.run import (
    CACHE_DIR,
    EVAL_NOW,
    RESULTS_TEST_PATH,
    corpus_chunks,
    evaluate_split,
    load_questions,
    rolled_back_kb,
)
from rag.chunking import rerank_text
from rag.retrieval import RetrievalParams, dense_candidates, fts_candidates, rrf_fuse

RRF_K = (10, 30, 60)
WEIGHTS = ((1.0, 1.0), (1.0, 0.5), (0.5, 1.0), (1.0, 0.25))  # (dense_weight, fts_weight)
FIXED = {"dense_k": 30, "fts_k": 30, "rerank_k": 20, "top_k": 6}
FUSION_KEYS = ("rrf_k", "dense_weight", "fts_weight")
UNGATED_KEYS = ("ungated@1", "ungated@3", "ungated@6")
CROWDING_FACTOR = 1.25
EXIT_OK, EXIT_NO_INTERVAL, EXIT_FROZEN = 0, 1, 2
# What the threshold must keep on dev (owner ruling 2026-12-18, final): the M4 gate levels
# themselves, "no extra margin": recall@6 and MRR@6 on the answerable questions, and the share
# of the out-of-domain dev questions refused.
DEV_FLOORS: dict[str, float] = {"recall@6": 0.90, "mrr@6": 0.70}
DEV_OUT_OF_DOMAIN_ABSTENTION = 0.90
SELECTION_RULE = (
    "fusion (rrf_k, dense_weight, fts_weight): highest ungated@6 on dev, then ungated@1, then"
    " the smallest rrf_k, then the weights ascending; threshold: lower edge = the lowest"
    " threshold at which dev out-of-domain abstention is >= 0.90 (out-of-domain: unanswerable,"
    " not near-miss; with n such questions and m = n - ceil(0.9 n), the (m+1)-th highest of"
    " their top scores, excluded), upper edge = the highest threshold with dev recall@6 >= 0.90"
    " and dev MRR@6 >= 0.70 at that fusion setting (the gate levels, no extra margin); with"
    " lower < upper the threshold is the geometric mean sqrt(lower * upper) of the two edges,"
    " otherwise no parameters are written; near-miss questions take no part"
)

Setting = Mapping[str, Any]
Row = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class DevFact:
    """What the gate on the top score needs to know about one dev question."""

    answerable: bool
    top_score: float  # the highest rerank score among the question's candidates
    gold_rank: int | None  # best gold chunk within the first 6 of the ranking; None: not there
    near_miss: bool = False  # a near-miss unanswerable question (meaningless when answerable)


class NoThresholdInterval(Exception):
    """The lower edge is not below the upper edge, or no threshold keeps the dev floors: stop
    and report (no second signal, no new parameter; the test split is not run)."""

    def __init__(self, lower: float, upper: float | None) -> None:
        self.lower, self.upper = lower, upper
        stated = "none (no threshold keeps the floors)" if upper is None else repr(upper)
        super().__init__(
            f"no threshold refuses at least {DEV_OUT_OF_DOMAIN_ABSTENTION:.2f} of the"
            f" out-of-domain dev questions and keeps recall@6 >= {DEV_FLOORS['recall@6']:.2f}"
            f" and MRR@6 >= {DEV_FLOORS['mrr@6']:.2f} on the dev split: lower edge (lowest"
            f" threshold with dev out-of-domain abstention >= {DEV_OUT_OF_DOMAIN_ABSTENTION:.2f},"
            f" excluded) {lower!r}, upper edge (highest threshold that keeps the two floors)"
            f" {stated}"
        )


class NoGeometricMean(ValueError):
    """The interval has no geometric mean inside it (a lower edge of 0.0 or below): the rule
    gives no threshold, so nothing is chosen."""

    def __init__(self, lower: float, upper: float) -> None:
        self.lower, self.upper = lower, upper
        super().__init__(
            f"the lower edge {lower!r} is not positive: the geometric mean with the upper edge"
            f" {upper!r} is not inside the interval"
        )


def _floors_hold_for_answerable(answerable: Sequence[DevFact], threshold: float) -> bool:
    kept = [f.gold_rank for f in answerable if f.top_score >= threshold]
    ranks = [rank for rank in kept if rank is not None]
    recall = len(ranks) / len(answerable)
    mrr = sum(1.0 / rank for rank in ranks) / len(answerable)
    return recall >= DEV_FLOORS["recall@6"] and mrr >= DEV_FLOORS["mrr@6"]


def _allowed_misses(n: int) -> int:
    """How many of n out-of-domain questions may answer while at least 0.90 of them are
    refused: `n - ceil(0.9 n)`, in integer arithmetic."""
    return n - -(-9 * n // 10)


def edges(facts: Sequence[DevFact]) -> tuple[float, float | None]:
    """`(lower, upper)` of the rule, whether or not they form an interval. lower: the lowest
    threshold at which out-of-domain abstention is at least 0.90, as an excluded edge: with n
    out-of-domain questions and m = n - ceil(0.9 n) allowed misses, the (m+1)-th highest
    out-of-domain top score (every threshold above it refuses at least ceil(0.9 n) of them, the
    score itself answers one too many; near-miss questions never move it). upper: the
    highest threshold at which recall@6 and MRR@6 keep `DEV_FLOORS`; both fall with the
    threshold and only change at an answerable top score (a top score equal to the threshold
    answers), so it is an answerable top score; None when no threshold keeps the floors."""
    out_of_domain = [f.top_score for f in facts if not f.answerable and not f.near_miss]
    answerable = [f for f in facts if f.answerable]
    if not out_of_domain or not answerable:
        raise ValueError("the interval needs answerable and out-of-domain questions")
    upper = next(
        (
            score
            for score in sorted({f.top_score for f in answerable}, reverse=True)
            if _floors_hold_for_answerable(answerable, score)
        ),
        None,
    )
    lower = sorted(out_of_domain, reverse=True)[_allowed_misses(len(out_of_domain))]
    return lower, upper


def threshold_interval(facts: Sequence[DevFact]) -> tuple[float, float] | None:
    """`(lower, upper)`: the thresholds t with `lower < t <= upper` are exactly those at which
    at least 0.90 of the out-of-domain questions are refused (`DEV_OUT_OF_DOMAIN_ABSTENTION`)
    and recall@6 and
    MRR@6 meet `DEV_FLOORS` on these questions; None when `lower >= upper` or no threshold
    keeps the floors. See `edges`."""
    lower, upper = edges(facts)
    if upper is None or not lower < upper:
        return None
    return lower, upper


def require_interval(facts: Sequence[DevFact]) -> tuple[float, float]:
    """The interval, or `NoThresholdInterval` (with both edges) when there is none."""
    lower, upper = edges(facts)
    if upper is None or not lower < upper:
        raise NoThresholdInterval(lower, upper)
    return lower, upper


def pick_threshold(lo: float, hi: float) -> float:
    """The geometric mean of the two edges, strictly between them. ValueError for an empty
    interval; `NoGeometricMean` (a ValueError) for a lower edge that is not positive."""
    if not lo < hi:
        raise ValueError("the interval is empty")
    if not lo > 0.0:
        raise NoGeometricMean(lo, hi)
    threshold = math.sqrt(lo * hi)
    if not lo < threshold < hi:  # edges closer than floating point can separate
        raise ValueError(f"no value lies strictly between the edges {lo!r} and {hi!r}")
    return threshold


def crowding(top_scores: Sequence[float], threshold: float, factor: float = CROWDING_FACTOR) -> int:
    """How many top scores lie within a factor `factor` of the threshold:
    `threshold / factor <= score <= threshold * factor` (the edges included)."""
    return sum(1 for score in top_scores if threshold / factor <= score <= threshold * factor)


def choose_fusion(rows: Sequence[tuple[Setting, Row]]) -> Setting:
    """The fusion setting of `[(setting, dev "all" row), ...]` with the best UNGATED ranking:
    ungated@6, then ungated@1, then the smallest rrf_k, dense_weight, fts_weight. Gated metrics
    and thresholds play no part; independent of the order of the rows."""
    if not rows:
        raise ValueError("no setting to choose from")

    def key(item: tuple[Setting, Row]) -> tuple[Any, ...]:
        setting, row = item
        return (
            -row["ungated@6"],
            -row["ungated@1"],
            setting["rrf_k"],
            setting["dense_weight"],
            setting["fts_weight"],
        )

    return min(rows, key=key)[0]


def _result(q: Mapping[str, Any], ranked: tuple[str, ...], gold: frozenset[str]) -> QuestionResult:
    """A dev question's ranking before any gate (`returned` is not used by the ungated rows)."""
    return QuestionResult(
        id=q["id"],
        lang=q["lang"],
        typo=bool(q["typo"]),
        answerable=bool(q["answerable"]),
        near_miss=bool(q["near_miss"]),
        status="ok",
        returned=ranked[: FIXED["top_k"]],
        ranked=ranked,
        gold=gold,
    )


def fusion_rows(
    questions: Sequence[Mapping[str, Any]],
    branches: Mapping[str, tuple[list[str], list[str]]],
    scores: Mapping[str, Mapping[str, float]],
    gold: Mapping[str, frozenset[str]],
) -> list[tuple[dict[str, Any], dict[str, Any], list[DevFact]]]:
    """Every fusion setting with its ungated dev "all" row and the dev facts, computed like
    `rag.retrieval.search` does it: fuse, keep `rerank_k`, order by score then chunk id."""
    out: list[tuple[dict[str, Any], dict[str, Any], list[DevFact]]] = []
    for rrf_k in RRF_K:
        for dense_weight, fts_weight in WEIGHTS:
            results: list[QuestionResult] = []
            facts: list[DevFact] = []
            for q in questions:
                dense_ids, fts_ids = branches[q["id"]]
                fused = rrf_fuse([dense_ids, fts_ids], [dense_weight, fts_weight], rrf_k)
                pairs = [(cid, scores[q["id"]][cid]) for cid, _ in fused[: FIXED["rerank_k"]]]
                pairs.sort(key=lambda pair: (-pair[1], pair[0]))
                result = _result(q, tuple(cid for cid, _ in pairs), gold[q["id"]])
                results.append(result)
                facts.append(
                    DevFact(
                        answerable=result.answerable,
                        top_score=pairs[0][1] if pairs else 0.0,
                        gold_rank=ungated_rank(result, FIXED["top_k"]),
                        near_miss=result.near_miss,
                    )
                )
            setting = {"rrf_k": rrf_k, "dense_weight": dense_weight, "fts_weight": fts_weight}
            row = dict(breakdown(results)["all"])
            out.append((setting, {k: row[k] for k in UNGATED_KEYS}, facts))
    return out


async def tune(cache_dir: Path) -> dict[str, Any]:
    """The content of `params.json`. Raises `NoThresholdInterval` when the edges leave no
    interval at the chosen fusion setting and `NoGeometricMean` when the lower edge is 0.0."""
    cache = KbCache.load(cache_dir)
    embedder, reranker = CachedEmbedder(cache), CachedReranker(cache)
    questions = load_questions("dev")
    texts = {
        c.chunk_id: rerank_text(c.section_path[0], c.section_path, c.text) for c in corpus_chunks()
    }
    published = corpus_chunks(published_only=True)
    gold = {q["id"]: gold_chunk_ids(q["gold"], published) for q in questions}
    async with rolled_back_kb(embedder) as factory, factory() as session:
        branches: dict[str, tuple[list[str], list[str]]] = {}
        scores: dict[str, dict[str, float]] = {}
        for q in questions:
            vector = cache.get_embedding(q["question"])
            dense_ids = await dense_candidates(session, vector, now=EVAL_NOW, k=FIXED["dense_k"])
            fts_ids = await fts_candidates(session, q["question"], now=EVAL_NOW, k=FIXED["fts_k"])
            branches[q["id"]] = (dense_ids, fts_ids)
            scores[q["id"]] = {
                cid: cache.get_rerank(q["question"], texts[cid])
                for cid in dict.fromkeys([*dense_ids, *fts_ids])
            }
        rows = fusion_rows(questions, branches, scores, gold)
        setting = dict(choose_fusion([(s, row) for s, row, _ in rows]))
        facts = next(f for s, _, f in rows if s == setting)
        lo, hi = require_interval(facts)
        threshold = pick_threshold(lo, hi)
        params = RetrievalParams(**FIXED, **setting, threshold=threshold)
        # The frozen dev numbers come from the real path (kb_search), not from the grid code.
        results = await evaluate_split(
            session, "dev", embedder=embedder, reranker=reranker, params=params, now=EVAL_NOW
        )
    dev_row = dict(breakdown(results)["all"])
    grid_row = next(row for s, row, _ in rows if s == setting)
    if any(dev_row[k] != grid_row[k] for k in UNGATED_KEYS):
        raise RuntimeError(
            "the grid evaluation and kb_search disagree on the ungated ranking of the chosen"
            f" setting: {grid_row} != {dev_row}"
        )
    below = {k: dev_row[k] for k, floor in DEV_FLOORS.items() if not dev_row[k] >= floor}
    if not dev_row["abstention_out_of_domain"] >= DEV_OUT_OF_DOMAIN_ABSTENTION:
        below["abstention_out_of_domain"] = dev_row["abstention_out_of_domain"]
    if below:
        raise RuntimeError(f"kb_search is below a dev floor at the chosen threshold: {below}")
    return {
        **FIXED,
        **setting,
        "threshold": threshold,
        "gate": "top_score",
        "rerank_input": "title_section_text",
        "threshold_interval": [lo, hi],
        "dev_floors": dict(DEV_FLOORS),
        "dev_out_of_domain_abstention": DEV_OUT_OF_DOMAIN_ABSTENTION,
        "dev_top_scores_within_factor_1_25": crowding([f.top_score for f in facts], threshold),
        "tuned_on": "dev",
        "tuned_at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "validity_instant": EVAL_NOW.isoformat().replace("+00:00", "Z"),
        "grid": {
            "rrf_k": list(RRF_K),
            "dense_weight": sorted({w[0] for w in WEIGHTS}),
            "fts_weight": sorted({w[1] for w in WEIGHTS}),
            "weight_pairs": [list(w) for w in WEIGHTS],
            "settings": len(rows),
            "ungated_ranking": [{**s, **row} for s, row, _ in rows],
        },
        "selection_rule": SELECTION_RULE,
        "dev_metrics": dev_row,
        "embedding_revision": cache.embedding_revision,
        "rerank_revision": cache.rerank_revision,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals.kb.tune",
        description="Choose the retrieval parameters on the dev split (from the cache and"
        " Postgres; no TEI) and write evals/kb/params.json: fusion by the ungated ranking, the"
        " threshold as the geometric mean of the lower edge (the lowest threshold at which dev"
        " out-of-domain abstention is >= 0.90) and the upper edge (the highest threshold with"
        " dev recall@6 >= 0.90 and dev MRR@6 >= 0.70: the gate levels, no extra margin). Exits"
        " non-zero and writes nothing when the lower edge is not below the upper edge or is"
        " 0.0. Refuses once the held-out split has been run.",
    )
    parser.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    parser.add_argument("--out", type=Path, default=PARAMS_PATH, help="parameter file to write")
    args = parser.parse_args(argv)
    if RESULTS_TEST_PATH.exists():
        print(
            f"kb tune: {RESULTS_TEST_PATH} exists: the held-out split has been run and the"
            " parameters are frozen (a later change to retrieval needs a new sample)",
            file=sys.stderr,
        )
        return EXIT_FROZEN
    try:
        data = asyncio.run(tune(args.cache_dir))
    except (NoThresholdInterval, NoGeometricMean) as exc:
        print(
            f"kb tune: {exc}; nothing was written: stop and report, do not run the test split",
            file=sys.stderr,
        )
        return EXIT_NO_INTERVAL
    out: Path = args.out
    out.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", "utf-8")
    lo, hi = data["threshold_interval"]
    print(f"wrote {out}")
    print(json.dumps({k: data[k] for k in (*FIXED, *FUSION_KEYS)}, sort_keys=True))
    print(f"lower edge (lowest threshold with dev out-of-domain abstention >= 0.90): {lo!r}")
    print(f"upper edge (highest threshold with dev recall@6 >= 0.90 and MRR@6 >= 0.70): {hi!r}")
    print(f"chosen threshold (geometric mean of the two edges): {data['threshold']!r}")
    print(
        f"dev top scores within a factor of {CROWDING_FACTOR} of it:"
        f" {data['dev_top_scores_within_factor_1_25']}"
    )
    print("dev: " + json.dumps(data["dev_metrics"], sort_keys=True))
    print(
        "the dev numbers sit at the gate levels with no margin, so the test result may fall on"
        " either side"
    )
    return EXIT_OK


__all__ = [
    "DEV_FLOORS",
    "DEV_OUT_OF_DOMAIN_ABSTENTION",
    "SELECTION_RULE",
    "DevFact",
    "NoGeometricMean",
    "NoThresholdInterval",
    "choose_fusion",
    "crowding",
    "edges",
    "fusion_rows",
    "main",
    "pick_threshold",
    "require_interval",
    "threshold_interval",
    "tune",
]

if __name__ == "__main__":
    raise SystemExit(main())
