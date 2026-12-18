"""`evals.kb.tune`: the pure layer of the parameter choice (M4.4, owner rulings 2026-12-18).

"Similarity can tell whether a section is about the question, not whether it answers it. So the
two kinds of unanswerable question get different requirements: out-of-domain (not near_miss):
retrieval must refuse them. Gate: abstention >= 0.90 on this subset. near-miss: reported at M4,
no gate."

"Threshold rule, fixed now: among thresholds where dev recall@6 >= 0.92 and dev MRR@6 >= 0.72,
take the highest one that also keeps dev out-of-domain abstention >= 0.90; report the interval
and how many dev top scores lie within +-0.0005 of the chosen value. If no threshold satisfies
this on dev, stop and report; do not run test." and "No second signal".

The gate is on the TOP score of a question: a question answers when its top rerank score is at
least the threshold, and then returns the top 6 of the ranking. So per dev question only four
facts matter, `DevFact(answerable, top_score, gold_rank, near_miss)`, where `gold_rank` is the
1-based position of the best gold chunk within the first 6 of the ranking (None: not in the top
6) and `near_miss` marks a near-miss unanswerable question (meaningless for answerable ones).

At threshold t: out-of-domain abstention = share of the unanswerable questions that are NOT
near-misses with top_score < t; recall@6 = share of answerable questions with top_score >= t and
a gold_rank; MRR@6 = mean of 1/gold_rank over the answerable questions that answer (0 for the
others). The three floors are `DEV_FLOORS`: 0.92 / 0.72 / 0.90. Abstention rises with t, recall
and MRR fall, so the feasible set is ONE interval: `threshold_interval(facts) = (lo, hi)` means
exactly the thresholds with `lo < t <= hi` (lo: the out-of-domain top score that must be
excluded, so near-miss questions never move it; hi: the answerable top score that must be kept);
None when the set is empty. `pick_threshold(lo, hi)` is `hi`, the highest threshold satisfying
the rule (a top score equal to the threshold answers).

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


def fact(answerable: bool, top: float, rank: int | None = None, near_miss: bool = False) -> Any:
    return tune().DevFact(answerable=answerable, top_score=top, gold_rank=rank, near_miss=near_miss)


def facts(
    out_of_domain: list[float],
    answerable: list[tuple[float, int | None]] | list[float],
    near_miss: list[float] | None = None,
) -> list[Any]:
    out = [fact(False, s) for s in out_of_domain]
    out += [fact(False, s, near_miss=True) for s in near_miss or []]
    for a in answerable:
        score, rank = a if isinstance(a, tuple) else (a, 1)
        out.append(fact(True, score, rank))
    return out


def test_the_dev_floors_are_the_ones_of_the_owner_ruling() -> None:
    assert tune().DEV_FLOORS == {"recall@6": 0.92, "mrr@6": 0.72, "abstention_out_of_domain": 0.90}


# --- threshold_interval: hand-made cases --------------------------------------------------------

# 10 out-of-domain questions: 1 of 10 may answer (abstention 0.9)
OUT_OF_DOMAIN = [0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09, 0.11, 0.30]
# 40 answerable questions, 0.41 ... 0.80, gold first: 3 of 40 may be lost (recall 37/40 = 0.925;
# 36/40 = 0.90 is below the floor)
ANSWERABLE = [(41 + i) / 100 for i in range(40)]
NEAR_MISS = [0.99, 0.95, 0.9, 0.7, 0.5, 0.45, 0.2, 0.05]  # on-topic: they can score anything


def test_a_clear_interval() -> None:
    lo, hi = tune().threshold_interval(facts(OUT_OF_DOMAIN, ANSWERABLE))
    assert lo == pytest.approx(0.11)  # the 2nd highest out-of-domain score must be excluded
    assert hi == pytest.approx(0.44)  # the 4th lowest answerable score must be kept


def test_near_miss_questions_never_move_the_interval() -> None:
    plain = tune().threshold_interval(facts(OUT_OF_DOMAIN, ANSWERABLE))
    for near in (NEAR_MISS, [0.99] * 30, [0.0] * 30, [0.5]):
        got = tune().threshold_interval(facts(OUT_OF_DOMAIN, ANSWERABLE, near))
        assert got == pytest.approx(plain), near


def test_the_edges_lo_excluded_hi_included() -> None:
    fs = facts(OUT_OF_DOMAIN, ANSWERABLE, NEAR_MISS)
    lo, hi = tune().threshold_interval(fs)
    assert not gates_hold(fs, lo)  # at lo the 0.11 question still answers: abstention 0.8
    assert gates_hold(fs, hi)  # a top score equal to the threshold answers
    assert gates_hold(fs, (lo + hi) / 2)
    assert not gates_hold(fs, hi + 1e-6)
    assert not gates_hold(fs, lo - 1e-6)


def test_empty_when_the_two_edges_meet() -> None:
    # four answerable questions are at 0.10 or below, three of them may go: hi = 0.10 < lo = 0.11
    fs = facts(OUT_OF_DOMAIN, [0.10, 0.08, 0.05, 0.04, *ANSWERABLE[4:]])
    assert tune().threshold_interval(fs) is None


def test_empty_when_lo_equals_hi() -> None:
    # t must be > 0.44 (a 0.44 out-of-domain question is the 2nd highest) and <= 0.44
    out = [0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09, 0.44, 0.60]
    assert tune().threshold_interval(facts(out, ANSWERABLE)) is None
    out[8] = 0.43  # one hair lower and there is room
    lo, hi = tune().threshold_interval(facts(out, ANSWERABLE))
    assert (lo, hi) == (pytest.approx(0.43), pytest.approx(0.44))


def test_all_out_of_domain_low_and_all_answerable_high() -> None:
    fs = facts([0.01] * 5, [0.5] * 5)  # 5 of 5 answerable must be kept: recall 0.8 < 0.92
    lo, hi = tune().threshold_interval(fs)
    assert (lo, hi) == (pytest.approx(0.01), pytest.approx(0.5))


def test_lo_is_zero_when_out_of_domain_abstention_holds_for_every_positive_threshold() -> None:
    lo, hi = tune().threshold_interval(facts([0.0] * 10, ANSWERABLE))
    assert lo == 0.0
    assert hi == pytest.approx(0.44)


def test_mrr_alone_can_bound_hi() -> None:
    """28 answerable questions have their gold section first, the lowest-scored ones at 0.1 and
    0.2; 12 have it 6th. Dropping the lowest keeps recall (39/40) and MRR (0.725); dropping two
    keeps recall (38/40 = 0.95) but MRR falls to 0.70 < 0.72."""
    answerable: list[tuple[float, int | None]] = [(0.1, 1), (0.2, 1)]
    answerable += [(0.3 + i / 100, 1) for i in range(26)]
    answerable += [(0.9 + i / 1000, 6) for i in range(12)]
    lo, hi = tune().threshold_interval(facts([0.05] * 10, answerable))
    assert (lo, hi) == (pytest.approx(0.05), pytest.approx(0.2))


def test_a_gold_section_outside_the_top_six_counts_as_a_miss_wherever_the_gate_is() -> None:
    # 4 of 40 answerable questions have no gold in the top 6: recall can never reach 0.92
    hits: list[tuple[float, int | None]] = [(0.5, 1)] * 36
    misses: list[tuple[float, int | None]] = [(0.5, None)] * 4
    assert tune().threshold_interval(facts([0.01] * 10, hits + misses)) is None


def test_three_misses_leave_no_room_for_a_further_loss() -> None:
    hits: list[tuple[float, int | None]] = [(0.5, 1)] * 37
    misses: list[tuple[float, int | None]] = [(0.9, None)] * 3
    lo, hi = tune().threshold_interval(facts([0.01] * 10, hits + misses))
    assert (lo, hi) == (pytest.approx(0.01), pytest.approx(0.5))  # t > 0.5 would lose a hit


def test_the_input_order_does_not_matter() -> None:
    fs = facts(OUT_OF_DOMAIN, ANSWERABLE, NEAR_MISS)
    assert tune().threshold_interval(fs) == tune().threshold_interval(list(reversed(fs)))


def test_ties_across_the_allowed_boundary_cannot_be_split() -> None:
    # the two highest out-of-domain scores are equal: excluding one excludes both, so t > 0.45,
    # and then more than three answerable questions are lost
    out = [0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09, 0.45, 0.45]
    assert tune().threshold_interval(facts(out, ANSWERABLE)) is None
    # without the tie there is room between the two
    out[8] = 0.40
    lo, hi = tune().threshold_interval(facts(out, ANSWERABLE))
    assert (lo, hi) == (pytest.approx(0.40), pytest.approx(0.44))


# --- a reference implementation of the floors, and the equivalence property -----------------------


def gates_hold(fs: list[Any], t: float) -> bool:
    out = [f for f in fs if not f.answerable and not f.near_miss]
    an = [f for f in fs if f.answerable]
    abstention = sum(1 for f in out if f.top_score < t) / len(out)
    kept = [f for f in an if f.top_score >= t and f.gold_rank is not None]
    recall = len(kept) / len(an)
    mrr = sum(1 / f.gold_rank for f in kept) / len(an)
    return abstention >= 0.90 and recall >= 0.92 and mrr >= 0.72


def test_the_reference_agrees_with_the_real_floors_on_a_hand_case() -> None:
    """`gates_hold` is the ground truth of the property below: tie it to `evals.kb.metrics`
    (the dev floors are the M4 gates raised to 0.92 / 0.72 for recall and MRR)."""
    from fakes.kb_cache import result

    fs = facts(OUT_OF_DOMAIN, ANSWERABLE, NEAR_MISS)
    metrics = kb_module("metrics")
    for t in (0.1, 0.11, 0.2, 0.4, 0.44, 0.45, 0.5, 0.7):
        rs: list[Any] = []
        for i, f in enumerate(fs):
            ranked = ("g", "x") if f.answerable else ("x",)
            returned = ranked if f.top_score >= t else ()
            gold = frozenset({"g"}) if f.answerable else frozenset()
            rs.append(
                result(
                    f"q{i}",
                    answerable=f.answerable,
                    near_miss=f.near_miss,
                    returned=returned,
                    ranked=ranked,
                    gold=gold,
                )
            )
        row = metrics.breakdown(rs)["all"]
        floors = tune().DEV_FLOORS
        holds = all(row[k] >= v for k, v in floors.items())
        assert holds == gates_hold(fs, t), t


scores = st.integers(1, 99).map(lambda i: i / 100)
fact_lists = st.tuples(
    st.lists(scores, min_size=1, max_size=14),  # out-of-domain
    # ranks 1, 2 and None only: their reciprocals add up exactly in binary floating point
    st.lists(st.tuples(scores, st.sampled_from([1, 1, 1, 1, 1, 2, None])), min_size=1, max_size=30),
    st.lists(scores, max_size=8),  # near-miss
)


@given(fact_lists)
@settings(max_examples=500, deadline=None)
def test_property_the_interval_is_exactly_the_set_where_all_floors_hold(
    data: tuple[list[float], list[tuple[float, int | None]], list[float]],
) -> None:
    out, an, near = data
    fs = facts(out, an, near)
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
    assert lo in set(out)  # an out-of-domain top score: near-miss scores never set it
    assert hi in {a for a, _ in an}  # an answerable top score
    for t in probes:
        assert gates_hold(fs, t) == (lo < t <= hi), t


@given(fact_lists, st.lists(scores, max_size=10))
@settings(max_examples=200, deadline=None)
def test_property_near_miss_questions_never_change_the_interval(
    data: tuple[list[float], list[tuple[float, int | None]], list[float]], more: list[float]
) -> None:
    out, an, near = data
    assert tune().threshold_interval(facts(out, an, near)) == tune().threshold_interval(
        facts(out, an, more)
    )


# --- pick_threshold --------------------------------------------------------------------------


def test_pick_threshold_is_the_highest_threshold_of_the_interval() -> None:
    assert tune().pick_threshold(0.11, 0.2) == 0.2
    assert tune().pick_threshold(0.0, 1.0) == 1.0


def test_the_picked_threshold_meets_the_floors_and_no_higher_one_does() -> None:
    fs = facts(OUT_OF_DOMAIN, ANSWERABLE, NEAR_MISS)
    lo, hi = tune().require_interval(fs)
    t = tune().pick_threshold(lo, hi)
    assert gates_hold(fs, t)
    assert not gates_hold(fs, t + 1e-9)


@pytest.mark.parametrize(("lo", "hi"), [(0.2, 0.2), (0.3, 0.2)])
def test_pick_threshold_needs_a_real_interval(lo: float, hi: float) -> None:
    with pytest.raises(ValueError, match=r".*"):
        tune().pick_threshold(lo, hi)


@given(st.floats(0.0, 0.5), st.floats(1e-6, 0.4))
@settings(max_examples=200, deadline=None)
def test_property_pick_threshold_is_the_upper_edge(lo: float, width: float) -> None:
    hi = lo + width
    t = tune().pick_threshold(lo, hi)
    assert t == hi
    assert lo < t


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
    threshold meets the dev floors (it does not add a signal or a parameter)."""
    assert issubclass(tune().NoThresholdInterval, Exception)
    empty = facts(OUT_OF_DOMAIN, [0.10, 0.08, 0.05, 0.04, *ANSWERABLE[4:]])
    with pytest.raises(tune().NoThresholdInterval):
        tune().require_interval(empty)


def test_require_interval_returns_the_interval_when_there_is_one() -> None:
    fs = facts(OUT_OF_DOMAIN, ANSWERABLE, NEAR_MISS)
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
