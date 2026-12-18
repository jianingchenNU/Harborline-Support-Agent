"""`evals.kb.tune`: the pure layer of the parameter choice (M4.4, owner ruling 2026-12-18).

"Pick the threshold for robustness, not for the best dev number: report the interval of
thresholds that meets all gates on dev, choose a value inside it away from both edges, and
report how many dev top scores lie within +-0.0005 of it. The backends differ by up to 0.00017,
so a threshold with scores crowded around it is not acceptable. If no interval exists after
step 1, stop and report; do not add a second signal or more parameters without asking."

The gate is on the TOP score of a question: a question answers when its top rerank score is at
least the threshold, and then returns the top 6 of the ranking. So per dev question only three
facts matter, `DevFact(answerable, top_score, gold_rank)`, where `gold_rank` is the 1-based
position of the best gold chunk within the first 6 of the ranking (None: not in the top 6).

At threshold t: abstention = share of unanswerable questions with top_score < t; recall@6 =
share of answerable questions with top_score >= t and a gold_rank; MRR@6 = mean of 1/gold_rank
over the answerable questions that answer (0 for the others). All three gates (0.90 / 0.90 /
0.70) must hold. Abstention rises with t, recall and MRR fall, so the feasible set is ONE
interval: `threshold_interval(facts) = (lo, hi)` means exactly the thresholds with
`lo < t <= hi` (lo is the top score of an unanswerable question that must be excluded, hi the
top score of an answerable question that must be kept); None when the set is empty.

Fusion parameters (rrf_k, weights) are chosen on the UNGATED ranking by `choose_fusion`.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.kb_cache import kb_module


def tune() -> Any:
    return kb_module("tune")


def fact(answerable: bool, top: float, rank: int | None = None) -> Any:
    return tune().DevFact(answerable=answerable, top_score=top, gold_rank=rank)


def facts(
    unanswerable: list[float], answerable: list[tuple[float, int | None]] | list[float]
) -> list[Any]:
    out = [fact(False, s) for s in unanswerable]
    for a in answerable:
        score, rank = a if isinstance(a, tuple) else (a, 1)
        out.append(fact(True, score, rank))
    return out


# --- threshold_interval: hand-made cases --------------------------------------------------------

UNANSWERABLE = [0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09, 0.11, 0.30]  # 1 of 10 may answer
ANSWERABLE = [0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.25, 0.2, 0.05]  # 1 of 10 may be lost


def test_a_clear_interval() -> None:
    lo, hi = tune().threshold_interval(facts(UNANSWERABLE, ANSWERABLE))
    assert lo == pytest.approx(0.11)  # the 2nd highest unanswerable score must be excluded
    assert hi == pytest.approx(0.20)  # the 2nd lowest answerable score must be kept


def test_the_edges_lo_excluded_hi_included() -> None:
    fs = facts(UNANSWERABLE, ANSWERABLE)
    lo, hi = tune().threshold_interval(fs)
    assert not gates_hold(fs, lo)  # at lo the 0.11 question still answers: abstention 0.8
    assert gates_hold(fs, hi)  # a top score equal to the threshold answers
    assert gates_hold(fs, (lo + hi) / 2)
    assert not gates_hold(fs, hi + 1e-6)
    assert not gates_hold(fs, lo - 1e-6)


def test_empty_when_the_two_edges_meet() -> None:
    # two answerable questions are at 0.2 or below, one of them must go: hi = 0.05 ... but the
    # 2nd highest unanswerable score is 0.11 > 0.05
    fs = facts(UNANSWERABLE, [0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.25, 0.1, 0.05])
    assert tune().threshold_interval(fs) is None


def test_empty_when_lo_equals_hi() -> None:
    # t must be > 0.2 (a 0.2 unanswerable question is the 2nd highest) and <= 0.2
    un = [0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09, 0.2, 0.30]
    fs = facts(un, ANSWERABLE)
    assert tune().threshold_interval(fs) is None
    # one hair lower and there is room
    un[8] = 0.19
    lo, hi = tune().threshold_interval(facts(un, ANSWERABLE))
    assert (lo, hi) == (pytest.approx(0.19), pytest.approx(0.20))


def test_all_unanswerable_low_and_all_answerable_high() -> None:
    fs = facts([0.01] * 5, [0.5] * 5)
    lo, hi = tune().threshold_interval(fs)
    assert (lo, hi) == (pytest.approx(0.01), pytest.approx(0.5))


def test_mrr_alone_can_bound_hi() -> None:
    """7 answerable questions have their gold section first (the lowest-scored one at 0.1),
    3 have it 6th. Dropping the lowest keeps recall at 0.90 but MRR falls to 0.65 < 0.70."""
    answerable: list[tuple[float, int | None]] = [
        (0.9, 1), (0.8, 1), (0.7, 1), (0.6, 1), (0.5, 1), (0.4, 1), (0.1, 1),
        (0.95, 6), (0.85, 6), (0.75, 6),
    ]  # fmt: skip
    lo, hi = tune().threshold_interval(facts([0.05] * 10, answerable))
    assert (lo, hi) == (pytest.approx(0.05), pytest.approx(0.1))


def test_a_gold_section_outside_the_top_six_counts_as_a_miss_wherever_the_gate_is() -> None:
    # 3 of 10 answerable questions have no gold in the top 6: recall can never reach 0.90
    hits: list[tuple[float, int | None]] = [(0.5, 1)] * 7
    misses: list[tuple[float, int | None]] = [(0.5, None)] * 3
    answerable = hits + misses
    assert tune().threshold_interval(facts([0.01] * 10, answerable)) is None


def test_recall_alone_can_make_the_set_empty() -> None:
    hits: list[tuple[float, int | None]] = [(0.5, 1)] * 8
    misses: list[tuple[float, int | None]] = [(0.5, None)] * 2
    answerable = hits + misses
    assert tune().threshold_interval(facts([0.01] * 10, answerable)) is None


def test_the_input_order_does_not_matter() -> None:
    fs = facts(UNANSWERABLE, ANSWERABLE)
    assert tune().threshold_interval(fs) == tune().threshold_interval(list(reversed(fs)))


def test_ties_across_the_allowed_boundary_cannot_be_split() -> None:
    # the two highest unanswerable scores are equal: excluding one excludes both, so t > 0.30,
    # and then four of the ten answerable questions are lost
    un = [0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09, 0.30, 0.30]
    assert tune().threshold_interval(facts(un, ANSWERABLE)) is None
    # with the answerable scores high enough there is room above the tie
    lo, hi = tune().threshold_interval(facts(un, [0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.35, 0.33, 0.32]))
    assert lo == pytest.approx(0.30)
    assert hi == pytest.approx(0.32)


# --- a reference implementation of the gates, and the equivalence property ----------------------


def gates_hold(fs: list[Any], t: float) -> bool:
    un = [f for f in fs if not f.answerable]
    an = [f for f in fs if f.answerable]
    abstention = sum(1 for f in un if f.top_score < t) / len(un)
    kept = [f for f in an if f.top_score >= t and f.gold_rank is not None]
    recall = len(kept) / len(an)
    mrr = sum(1 / f.gold_rank for f in kept) / len(an)
    return abstention >= 0.90 and recall >= 0.90 and mrr >= 0.70


def test_the_reference_agrees_with_the_real_gates_on_a_hand_case() -> None:
    """`gates_hold` is the ground truth of the property below: tie it to `evals.kb.metrics`."""
    from fakes.kb_cache import result

    fs = facts(UNANSWERABLE, ANSWERABLE)
    for t in (0.1, 0.15, 0.2, 0.25, 0.5):
        rs: list[Any] = []
        for i, f in enumerate(fs):
            ranked = ("g", "x") if f.answerable else ("x",)
            returned = ranked if f.top_score >= t else ()
            gold = frozenset({"g"}) if f.answerable else frozenset()
            rs.append(
                result(
                    f"q{i}", answerable=f.answerable, returned=returned, ranked=ranked, gold=gold
                )
            )
        row = kb_module("metrics").breakdown(rs)["all"]
        assert (not kb_module("metrics").gate_failures(row)) == gates_hold(fs, t), t


scores = st.integers(1, 99).map(lambda i: i / 100)
fact_lists = st.tuples(
    st.lists(scores, min_size=1, max_size=14),
    # ranks 1, 2 and None only: their reciprocals add up exactly in binary floating point
    st.lists(st.tuples(scores, st.sampled_from([1, 1, 1, 2, None])), min_size=1, max_size=14),
)


@given(fact_lists)
@settings(max_examples=400, deadline=None)
def test_property_the_interval_is_exactly_the_set_where_all_gates_hold(
    data: tuple[list[float], list[tuple[float, int | None]]],
) -> None:
    un, an = data
    fs = facts(un, an)
    interval = tune().threshold_interval(fs)
    distinct = sorted({f.top_score for f in fs})
    probes = [
        0.0,
        1.0,
        *distinct,
        *((a + b) / 2 for a, b in itertools.pairwise(distinct)),
    ]
    probes += [distinct[0] - 0.005, distinct[-1] + 0.005]
    if interval is None:
        assert not any(gates_hold(fs, t) for t in probes)
        return
    lo, hi = interval
    assert lo < hi
    assert lo in set(un)  # an unanswerable top score
    assert hi in {a for a, _ in an}  # an answerable top score
    for t in probes:
        assert gates_hold(fs, t) == (lo < t <= hi), t


# --- pick_threshold --------------------------------------------------------------------------


def test_pick_threshold_is_the_midpoint() -> None:
    assert tune().pick_threshold(0.11, 0.2) == pytest.approx(0.155)
    assert tune().pick_threshold(0.0, 1.0) == pytest.approx(0.5)


@pytest.mark.parametrize(("lo", "hi"), [(0.2, 0.2), (0.3, 0.2)])
def test_pick_threshold_needs_a_real_interval(lo: float, hi: float) -> None:
    with pytest.raises(ValueError, match=r".*"):
        tune().pick_threshold(lo, hi)


@given(st.floats(0.0, 0.5), st.floats(1e-6, 0.4))
@settings(max_examples=200, deadline=None)
def test_property_pick_threshold_is_strictly_inside_and_equidistant(
    lo: float, width: float
) -> None:
    hi = lo + width
    t = tune().pick_threshold(lo, hi)
    assert lo < t < hi
    assert t - lo == pytest.approx(hi - t, abs=1e-12)


# --- crowding --------------------------------------------------------------------------------


def test_crowding_counts_scores_within_the_radius_of_the_threshold() -> None:
    near = [0.0289, 0.0291, 0.0285, 0.0300, 0.0100, 0.9]
    assert tune().crowding(near, 0.0289) == 3  # 0.0289 itself, 0.0291 and 0.0285 (0.0004 away)
    assert tune().crowding(near, 0.0289, radius=0.0001) == 1
    assert tune().crowding(near, 0.0289, radius=0.0021) == 4


def test_crowding_edge_is_included_and_the_default_radius_is_0_0005() -> None:
    assert tune().crowding([0.75, 0.25, 0.5, 0.8], 0.5, radius=0.25) == 3  # exact in binary
    assert tune().crowding([0.0292], 0.0289) == 1
    assert tune().crowding([0.0295], 0.0289) == 0
    assert tune().crowding([], 0.5) == 0


@given(st.lists(st.floats(0.0, 1.0), max_size=30), st.floats(0.0, 1.0), st.floats(0.0, 0.2))
@settings(max_examples=200, deadline=None)
def test_property_crowding_is_the_count_of_close_scores_and_monotone_in_the_radius(
    xs: list[float], t: float, radius: float
) -> None:
    n = tune().crowding(xs, t, radius=radius)
    assert n == sum(1 for x in xs if abs(x - t) <= radius)
    assert 0 <= n <= len(xs)
    assert tune().crowding(xs, t, radius=radius / 2) <= n


# --- the "no interval" contract of the CLI --------------------------------------------------------


def test_no_interval_raises_a_dedicated_error_so_the_cli_can_stop() -> None:
    """`python -m evals.kb.tune` stops with a non-zero exit and writes no params.json when no
    threshold meets all gates on dev (it does not add a signal or a parameter)."""
    assert issubclass(tune().NoThresholdInterval, Exception)
    empty = facts(UNANSWERABLE, [0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.25, 0.1, 0.05])
    with pytest.raises(tune().NoThresholdInterval):
        tune().require_interval(empty)


def test_require_interval_returns_the_interval_when_there_is_one() -> None:
    fs = facts(UNANSWERABLE, ANSWERABLE)
    assert tune().require_interval(fs) == tune().threshold_interval(fs)


# --- choose_fusion -----------------------------------------------------------------------------


def setting(rrf_k: int = 60, dw: float = 1.0, fw: float = 1.0) -> dict[str, Any]:
    return {"rrf_k": rrf_k, "dense_weight": dw, "fts_weight": fw}


def ung(at6: float, at1: float) -> dict[str, float]:
    return {"ungated@6": at6, "ungated@1": at1}


def fusion(rows: list[tuple[dict[str, Any], dict[str, float]]]) -> dict[str, Any]:
    return dict(tune().choose_fusion(rows))


def test_fusion_highest_ungated_at_6_wins() -> None:
    a, b = setting(10), setting(30)
    assert fusion([(a, ung(0.90, 0.9)), (b, ung(0.95, 0.5))]) == b


def test_fusion_ties_on_at_6_go_to_ungated_at_1() -> None:
    a, b = setting(10), setting(30)
    assert fusion([(a, ung(0.9, 0.6)), (b, ung(0.9, 0.7))]) == b


def test_fusion_then_the_smallest_rrf_k() -> None:
    a, b, c = setting(60), setting(10), setting(30)
    r = ung(0.9, 0.7)
    assert fusion([(a, r), (b, r), (c, r)]) == b


def test_fusion_then_the_weights_in_ascending_order() -> None:
    a, b, c = setting(10, 1.0, 1.0), setting(10, 0.5, 1.0), setting(10, 0.5, 0.25)
    r = ung(0.9, 0.7)
    assert fusion([(a, r), (b, r), (c, r)]) == c  # dense_weight first, then fts_weight


def test_fusion_ignores_the_gated_metrics_and_the_threshold() -> None:
    a, b = setting(10), setting(30)
    rows = [
        (a, {**ung(0.9, 0.5), "recall@6": 0.1, "abstention": 0.1}),
        (b, {**ung(0.8, 0.9), "recall@6": 0.99, "abstention": 0.99}),
    ]
    assert fusion(rows) == a


def test_fusion_empty_is_an_error() -> None:
    with pytest.raises(ValueError, match=r".*"):
        fusion([])


@given(
    st.lists(
        st.tuples(
            st.integers(10, 100),
            st.sampled_from([(1.0, 1.0), (1.0, 0.5), (0.5, 1.0), (1.0, 0.25)]),
            st.integers(0, 4),
            st.integers(0, 4),
        ),
        min_size=1,
        max_size=10,
        unique_by=lambda t: (t[0], t[1]),
    ),
    st.randoms(use_true_random=False),
)
@settings(max_examples=100, deadline=None)
def test_property_fusion_choice_is_order_independent_and_one_of_the_rows(
    items: list[tuple[int, tuple[float, float], int, int]], rnd: Any
) -> None:
    rows = [(setting(k, w[0], w[1]), ung(a / 4, b / 4)) for k, w, a, b in items]
    shuffled = list(rows)
    rnd.shuffle(shuffled)
    assert fusion(rows) == fusion(shuffled)
    assert fusion(rows) in [r[0] for r in rows]
    best = max((r[1]["ungated@6"], r[1]["ungated@1"]) for r in rows)
    chosen = next(r for r in rows if r[0] == fusion(rows))
    assert (chosen[1]["ungated@6"], chosen[1]["ungated@1"]) == best
