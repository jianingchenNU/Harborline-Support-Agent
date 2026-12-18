"""Pure retrieval metrics on kb_search's final output (M4.4).

Owner decision: "Metrics are computed on kb_search's final output, after the threshold and the
cap of 6. Report in addition: false abstention on answerable questions, and every metric broken
down by language (English, German, French) and by typo / clean. The gates stay on the overall
test numbers."

Definitions (`returned` is the ordered list of chunk ids kb_search gave back, at most 6):

- recall@k: share of answerable questions with a gold chunk among the first k returned;
- MRR@k: mean over answerable questions of 1 / rank of the best gold chunk within the first k
  (0 when there is none);
- abstention: share of unanswerable questions for which nothing was returned;
- false abstention: share of answerable questions for which nothing was returned.

Owner ruling 2026-12-18: "Report, beside the gated metrics on kb_search's final output: the
ungated ranking (correct section in top 1 / top 3 / top 6 before any threshold) and the gate's
own accuracy (abstention on unanswerable, false abstention on answerable)". `ranked` is the
ordered list of every reranked candidate before the gate:

- ungated@k (k = 1, 3, 6): share of answerable questions with a gold chunk among the first k
  ranked candidates, whatever the gate decided. Never gated.

Owner ruling 2026-12-18 (second): "Similarity can tell whether a section is about the question,
not whether it answers it. So the two kinds of unanswerable question get different
requirements: out-of-domain (not near_miss): retrieval must refuse them. Gate: abstention ≥ 0.90
on this subset. near-miss: reported at M4, no gate. Deciding them needs reading comprehension,
which is the M6 grounding guard's job." and "The original overall abstention figure is still
reported, labelled "original gate, not met" if so."

- abstention_out_of_domain: abstention over the unanswerable questions that are not
  near-misses (`n_out_of_domain` of them). Gated.
- abstention_near_miss: abstention over the near-miss questions (`n_near_miss`). No gate.
- `GATES` are the M4 gates on the overall row of the test split; the overall `abstention` is
  compared with `ORIGINAL_ABSTENTION_GATE` by `original_abstention_gate_met` for the label only.

Groups: `near_miss` = questions flagged near_miss (all unanswerable); `out_of_scope` =
unanswerable questions that are not near-misses (the out-of-domain subset as a group). A metric
with an empty denominator is None in a breakdown row; the functions raise ValueError.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from rag.chunking import Chunk

# The M4 gates (eval.md §2 and §2.3, owner ruling 2026-12-18): the abstention gate is on the
# out-of-domain questions only.
GATES: dict[str, float] = {"recall@6": 0.90, "mrr@6": 0.70, "abstention_out_of_domain": 0.90}
# The gate as first written, on all unanswerable questions: still reported, not gated at M4
# (it moves to the M6 end-to-end gate).
ORIGINAL_ABSTENTION_GATE = 0.90
INTRODUCTION = "(introduction)"
SECTION_SEPARATOR = " > "
GROUPS = ("all", "lang=en", "lang=de", "lang=fr", "typo", "clean", "near_miss", "out_of_scope")


@dataclass(frozen=True, slots=True)
class QuestionResult:
    id: str
    lang: str
    typo: bool
    answerable: bool
    near_miss: bool
    status: str  # kb_search status: "ok" or "no_match"
    returned: tuple[str, ...]  # chunk ids, best first
    ranked: tuple[str, ...]  # every reranked candidate before the gate, best first
    gold: frozenset[str]  # chunk ids; empty for an unanswerable question


def _answerable(results: Sequence[QuestionResult]) -> list[QuestionResult]:
    rows = [r for r in results if r.answerable]
    if not rows:
        raise ValueError("no answerable question")
    return rows


def _unanswerable(results: Sequence[QuestionResult]) -> list[QuestionResult]:
    rows = [r for r in results if not r.answerable]
    if not rows:
        raise ValueError("no unanswerable question")
    return rows


def _rank_in(chunk_ids: Sequence[str], gold: frozenset[str], k: int) -> int | None:
    for rank, chunk_id in enumerate(chunk_ids[:k], start=1):
        if chunk_id in gold:
            return rank
    return None


def _best_rank(result: QuestionResult, k: int) -> int | None:
    return _rank_in(result.returned, result.gold, k)


def ungated_rank(result: QuestionResult, k: int = 6) -> int | None:
    """1-based position of the best gold chunk within the first k of the ranking before the
    gate; None when there is none."""
    return _rank_in(result.ranked, result.gold, k)


def recall_at(results: Sequence[QuestionResult], k: int) -> float:
    rows = _answerable(results)
    return sum(1 for r in rows if _best_rank(r, k) is not None) / len(rows)


def ungated_recall_at(results: Sequence[QuestionResult], k: int) -> float:
    rows = _answerable(results)
    return sum(1 for r in rows if ungated_rank(r, k) is not None) / len(rows)


def mrr_at(results: Sequence[QuestionResult], k: int = 6) -> float:
    rows = _answerable(results)
    ranks = [_best_rank(r, k) for r in rows]
    return sum(1.0 / rank for rank in ranks if rank is not None) / len(rows)


def abstention(results: Sequence[QuestionResult]) -> float:
    rows = _unanswerable(results)
    return sum(1 for r in rows if not r.returned) / len(rows)


def _is_out_of_domain(result: QuestionResult) -> bool:
    return not result.answerable and not result.near_miss


def _is_near_miss(result: QuestionResult) -> bool:
    return not result.answerable and result.near_miss


def abstention_out_of_domain(results: Sequence[QuestionResult]) -> float:
    """Abstention over the unanswerable questions that are not near-misses (gated at M4)."""
    rows = [r for r in results if _is_out_of_domain(r)]
    if not rows:
        raise ValueError("no out-of-domain question")
    return sum(1 for r in rows if not r.returned) / len(rows)


def abstention_near_miss(results: Sequence[QuestionResult]) -> float:
    """Abstention over the near-miss unanswerable questions (reported at M4, no gate)."""
    rows = [r for r in results if _is_near_miss(r)]
    if not rows:
        raise ValueError("no near-miss question")
    return sum(1 for r in rows if not r.returned) / len(rows)


def false_abstention(results: Sequence[QuestionResult]) -> float:
    rows = _answerable(results)
    return sum(1 for r in rows if not r.returned) / len(rows)


class Breakdown(dict[str, dict[str, Any]]):
    """`{group: {metric: value}}` (a plain mapping in JSON) which also remembers the ids, never
    the text, of the questions that went wrong, for the report."""

    missed: tuple[str, ...] = ()  # answerable, no gold chunk among the returned
    answered: tuple[str, ...] = ()  # unanswerable, something was returned


_SELECT: dict[str, Callable[[QuestionResult], bool]] = {
    "all": lambda r: True,
    "lang=en": lambda r: r.lang == "en",
    "lang=de": lambda r: r.lang == "de",
    "lang=fr": lambda r: r.lang == "fr",
    "typo": lambda r: r.typo,
    "clean": lambda r: not r.typo,
    "near_miss": lambda r: r.near_miss,
    "out_of_scope": _is_out_of_domain,
}


def _row(rows: Sequence[QuestionResult]) -> dict[str, Any]:
    n_answerable = sum(1 for r in rows if r.answerable)
    n_unanswerable = len(rows) - n_answerable
    n_out_of_domain = sum(1 for r in rows if _is_out_of_domain(r))
    n_near_miss = sum(1 for r in rows if _is_near_miss(r))
    has_a, has_u = n_answerable > 0, n_unanswerable > 0
    return {
        "n_answerable": n_answerable,
        "n_unanswerable": n_unanswerable,
        "recall@1": recall_at(rows, 1) if has_a else None,
        "recall@3": recall_at(rows, 3) if has_a else None,
        "recall@6": recall_at(rows, 6) if has_a else None,
        "mrr@6": mrr_at(rows, 6) if has_a else None,
        "abstention": abstention(rows) if has_u else None,
        "false_abstention": false_abstention(rows) if has_a else None,
        "ungated@1": ungated_recall_at(rows, 1) if has_a else None,
        "ungated@3": ungated_recall_at(rows, 3) if has_a else None,
        "ungated@6": ungated_recall_at(rows, 6) if has_a else None,
        "n_out_of_domain": n_out_of_domain,
        "n_near_miss": n_near_miss,
        "abstention_out_of_domain": abstention_out_of_domain(rows) if n_out_of_domain else None,
        "abstention_near_miss": abstention_near_miss(rows) if n_near_miss else None,
    }


def breakdown(results: Sequence[QuestionResult]) -> Breakdown:
    out = Breakdown()
    for group in GROUPS:
        out[group] = _row([r for r in results if _SELECT[group](r)])
    out.missed = tuple(r.id for r in results if r.answerable and _best_rank(r, 6) is None)
    out.answered = tuple(r.id for r in results if not r.answerable and r.returned)
    return out


def gate_failures(row: Mapping[str, Any]) -> list[str]:
    """One line per gated metric of the row that is below its gate (or has no value)."""
    out: list[str] = []
    for metric, gate in GATES.items():
        value = row.get(metric)
        if value is None:
            out.append(f"{metric}: no value, gate {gate:.2f}")
        elif value < gate:
            out.append(f"{metric}: {value:.3f} is below the gate {gate:.2f}")
    return out


def original_abstention_gate_met(row: Mapping[str, Any]) -> bool:
    """Whether the overall abstention of the row (all unanswerable questions, near-misses
    included) reaches the original 0.90. Reported beside the gates, never a gate; a row
    without a value does not meet it."""
    value = row.get("abstention")
    return value is not None and float(value) >= ORIGINAL_ABSTENTION_GATE


def gold_chunk_ids(gold: Sequence[Mapping[str, str]], chunks: Sequence[Chunk]) -> frozenset[str]:
    """The chunk ids of the gold sections. `chunks` are the chunks of the published documents;
    `(introduction)` is the chunk whose section path is just the title. A section split into
    several chunks gives all of them. An unknown document or section is an error."""
    out: set[str] = set()
    for entry in gold:
        doc_id, section = entry["doc_id"], entry["section"]
        of_doc = [c for c in chunks if c.doc_id == doc_id]
        if not of_doc:
            raise ValueError(f"gold names an unknown or unpublished document: {doc_id!r}")
        if section == INTRODUCTION:
            found = [c for c in of_doc if len(c.section_path) == 1]
        else:
            found = [c for c in of_doc if SECTION_SEPARATOR.join(c.section_path[1:]) == section]
        if not found:
            raise ValueError(f"gold names an unknown section of {doc_id!r}: {section!r}")
        out.update(c.chunk_id for c in found)
    return frozenset(out)


__all__ = [
    "GATES",
    "GROUPS",
    "ORIGINAL_ABSTENTION_GATE",
    "Breakdown",
    "QuestionResult",
    "abstention",
    "abstention_near_miss",
    "abstention_out_of_domain",
    "breakdown",
    "false_abstention",
    "gate_failures",
    "gold_chunk_ids",
    "mrr_at",
    "original_abstention_gate_met",
    "recall_at",
    "ungated_rank",
    "ungated_recall_at",
]
