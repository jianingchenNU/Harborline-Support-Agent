"""`rag.retrieval.apply_gate`: the answer-or-abstain gate on the top rerank score (M4.4).

Owner ruling 2026-12-18: "the threshold gates answer-or-abstain on the top score, then the top 6
are returned". After the single rerank call: if the HIGHEST score is below the threshold the
outcome is `no_match` (no hits); otherwise the hits are the top `min(top_k, 6)` candidates by
score, ties by chunk id, INCLUDING candidates whose own score is below the threshold. A top
score equal to the threshold answers.

`apply_gate(scored, *, threshold, top_k)`: `scored` is `[(chunk_id, rerank_score), ...]` in any
order; the result is the kept `(chunk_id, score)` pairs best first, `[]` for an abstention.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.embedder import rag_module


def gate(scored: list[tuple[str, float]], threshold: float, top_k: int = 6) -> list[Any]:
    return list(rag_module("retrieval").apply_gate(scored, threshold=threshold, top_k=top_k))


SCORED = [("c", 0.10), ("a", 0.50), ("b", 0.50), ("d", 0.02), ("e", 0.30)]


def test_top_score_above_the_threshold_answers_with_lower_scores_included() -> None:
    got = gate(SCORED, 0.4)
    assert got == [("a", 0.50), ("b", 0.50), ("e", 0.30), ("c", 0.10), ("d", 0.02)]


def test_top_score_below_the_threshold_abstains() -> None:
    assert gate(SCORED, 0.51) == []


def test_top_score_equal_to_the_threshold_answers() -> None:
    assert [cid for cid, _ in gate(SCORED, 0.50)][:2] == ["a", "b"]
    assert gate(SCORED, 0.50) != []


def test_ties_are_broken_by_chunk_id() -> None:
    assert [cid for cid, _ in gate([("z", 0.5), ("m", 0.5), ("a", 0.5)], 0.1)] == ["a", "m", "z"]


def test_the_cap_is_top_k_and_never_more_than_six() -> None:
    many = [(f"c{i:02d}", 1.0 - i / 100) for i in range(20)]
    assert [c for c, _ in gate(many, 0.5)] == [f"c{i:02d}" for i in range(6)]
    assert len(gate(many, 0.5, top_k=2)) == 2
    assert len(gate(many, 0.5, top_k=1)) == 1
    assert len(gate(many, 0.0, top_k=6)) == 6
    assert len(gate(many[:3], 0.0)) == 3


def test_nothing_scored_abstains() -> None:
    assert gate([], 0.0) == []


def test_threshold_zero_answers_whenever_anything_was_scored() -> None:
    assert len(gate([("a", 0.0)], 0.0)) == 1


def test_input_order_does_not_matter() -> None:
    assert gate(SCORED, 0.2) == gate(list(reversed(SCORED)), 0.2)


scores = st.lists(
    st.tuples(st.text("abcdefgh", min_size=1, max_size=3), st.floats(0.0, 1.0)),
    max_size=25,
    unique_by=lambda t: t[0],
)


@given(scores, st.floats(0.0, 1.0), st.integers(1, 6))
@settings(max_examples=300, deadline=None)
def test_property_gate_semantics(scored: list[tuple[str, float]], t: float, top_k: int) -> None:
    got = gate(scored, t, top_k)
    if not scored or max(s for _, s in scored) < t:
        assert got == []
        return
    ordered = sorted(scored, key=lambda p: (-p[1], p[0]))
    assert got == ordered[: min(top_k, 6)]
    assert 1 <= len(got) <= 6
    assert got[0][1] >= t  # the answer is led by a score that cleared the gate


@given(scores, st.floats(0.0, 1.0))
@settings(max_examples=200, deadline=None)
def test_property_answer_or_abstain_depends_on_the_top_score_only(
    scored: list[tuple[str, float]], t: float
) -> None:
    got = gate(scored, t)
    assert bool(got) == bool(scored and max(s for _, s in scored) >= t)


@pytest.mark.parametrize("top_k", [0, 7, -1])
def test_top_k_out_of_range_is_rejected_or_capped_but_never_exceeds_six(top_k: int) -> None:
    many = [(f"c{i}", 0.9) for i in range(10)]
    try:
        got = gate(many, 0.1, top_k)
    except ValueError:
        return
    assert len(got) <= 6
