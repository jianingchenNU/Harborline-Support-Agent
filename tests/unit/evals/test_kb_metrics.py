"""`evals.kb.metrics` (M4.4): pure retrieval metrics on kb_search's final output.

Owner decisions: "Metrics are computed on kb_search's final output, after the threshold and the
cap of 6. Report in addition: false abstention on answerable questions, and every metric broken
down by language (English, German, French) and by typo / clean. The gates stay on the overall
test numbers." and "it reports recall@1 and recall@3 beside recall@6".

Owner ruling 2026-12-18: "Report, beside the gated metrics on kb_search's final output: the
ungated ranking (correct section in top 1 / top 3 / top 6 before any threshold) and the gate's
own accuracy (abstention on unanswerable, false abstention on answerable)". `QuestionResult.ranked`
holds the reranked candidate ids before the gate; `ungated_recall_at(results, k)` is recall of
`ranked[:k]` over answerable questions, and every breakdown row carries `ungated@1`, `ungated@3`
and `ungated@6`.

Owner ruling 2026-12-18: "Similarity can tell whether a section is about the question, not
whether it answers it. So the two kinds of unanswerable question get different requirements:
out-of-domain (not near_miss): retrieval must refuse them. Gate: abstention >= 0.90 on this
subset. near-miss: reported at M4, no gate." and "The original overall abstention figure is
still reported, labelled "original gate, not met" if so." So `abstention_out_of_domain` and
`abstention_near_miss` are pure functions and every breakdown row carries them with the counts
`n_out_of_domain` and `n_near_miss`; GATES gates the out-of-domain abstention, and
`original_abstention_gate_met(row)` is the overall `abstention` against 0.90.

Group semantics fixed here: `near_miss` = questions flagged near_miss (all unanswerable);
`out_of_scope` = unanswerable questions that are not near-misses; `typo` / `clean` split on the
typo flag. A metric with an empty denominator in a group is None.
"""

from __future__ import annotations

import math
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.kb_cache import GROUPS, METRIC_KEYS, UNGATED_KEYS, kb_module, result


def m() -> Any:
    return kb_module("metrics")


def example() -> list[Any]:
    return [
        result("a", returned=("x", "g", "y")),  # gold at rank 2
        result("b", returned=("g",)),  # rank 1
        result("c", returned=()),  # nothing returned: miss and false abstention
        result("d", returned=("x", "y", "z", "w", "v", "g")),  # rank 6
        result("e", answerable=False, returned=()),  # abstains
        result("f", answerable=False, returned=("x",)),  # answers although it should not
    ]


# --- hand-computed examples ----------------------------------------------------------------


def test_recall_at_k_hand_computed() -> None:
    r = example()
    assert m().recall_at(r, 1) == pytest.approx(1 / 4)
    assert m().recall_at(r, 3) == pytest.approx(2 / 4)
    assert m().recall_at(r, 6) == pytest.approx(3 / 4)


def test_mrr_hand_computed() -> None:
    assert m().mrr_at(example()) == pytest.approx((0.5 + 1.0 + 0.0 + 1 / 6) / 4)
    assert m().mrr_at(example(), 3) == pytest.approx((0.5 + 1.0 + 0.0 + 0.0) / 4)


def test_abstention_and_false_abstention() -> None:
    assert m().abstention(example()) == pytest.approx(1 / 2)
    assert m().false_abstention(example()) == pytest.approx(1 / 4)


def test_second_gold_chunk_counts_and_best_rank_wins() -> None:
    r = [result("a", returned=("x", "g2", "g1"), gold=frozenset({"g1", "g2"}))]
    assert m().recall_at(r, 1) == 0.0
    assert m().recall_at(r, 2) == 1.0
    assert m().mrr_at(r) == pytest.approx(0.5)


def test_unanswerable_questions_do_not_enter_recall_or_mrr() -> None:
    r = [result("a", returned=("g",)), result("u", answerable=False, returned=("g",))]
    assert m().recall_at(r, 6) == 1.0
    assert m().mrr_at(r) == 1.0


@pytest.mark.parametrize("fn", ["recall_at", "mrr_at", "false_abstention"])
def test_no_answerable_question_raises(fn: str) -> None:
    only_unanswerable = [result("u", answerable=False)]
    args: tuple[Any, ...] = (only_unanswerable, 6) if fn == "recall_at" else (only_unanswerable,)
    with pytest.raises(ValueError, match=r".*"):
        getattr(m(), fn)(*args)


def test_no_unanswerable_question_raises_for_abstention() -> None:
    with pytest.raises(ValueError, match=r".*"):
        m().abstention([result("a", returned=("g",))])


# --- abstention by kind of unanswerable question ------------------------------------------------


def kinds() -> list[Any]:
    return [
        result("a", returned=("g",)),  # answerable: in neither subset
        result("o1", answerable=False, returned=()),  # out-of-domain, abstains
        result("o2", answerable=False, returned=()),  # out-of-domain, abstains
        result("o3", answerable=False, returned=("x",)),  # out-of-domain, answers
        result("o4", answerable=False, returned=()),  # out-of-domain, abstains
        result("n1", answerable=False, returned=("x",), near_miss=True),  # near-miss, answers
        result("n2", answerable=False, returned=(), near_miss=True),  # near-miss, abstains
    ]


def test_abstention_out_of_domain_and_near_miss_hand_computed() -> None:
    assert m().abstention_out_of_domain(kinds()) == pytest.approx(3 / 4)
    assert m().abstention_near_miss(kinds()) == pytest.approx(1 / 2)
    assert m().abstention(kinds()) == pytest.approx(4 / 6)  # the overall figure is unchanged


def test_each_subset_ignores_the_other_kind_and_the_answerable_questions() -> None:
    only_near = [result("n", answerable=False, near_miss=True, returned=("x",))]
    only_out = [result("o", answerable=False, returned=())]
    assert m().abstention_near_miss(only_near) == 0.0
    assert m().abstention_out_of_domain(only_out) == 1.0
    with pytest.raises(ValueError, match=r".*"):
        m().abstention_out_of_domain(only_near)
    with pytest.raises(ValueError, match=r".*"):
        m().abstention_near_miss(only_out)


@pytest.mark.parametrize("fn", ["abstention_out_of_domain", "abstention_near_miss"])
def test_a_subset_without_a_question_raises(fn: str) -> None:
    for rs in ([], [result("a", returned=("g",))]):
        with pytest.raises(ValueError, match=r".*"):
            getattr(m(), fn)(rs)


@given(st.lists(st.tuples(st.booleans(), st.booleans(), st.booleans())))
@settings(max_examples=100, deadline=None)
def test_property_the_subset_figures_are_shares_of_their_own_subset(
    items: list[tuple[bool, bool, bool]],
) -> None:
    rs = [
        result(
            f"q{i}",
            answerable=ans,
            near_miss=nm and not ans,
            returned=("x",) if answers else (),
            gold=frozenset({"g"}) if ans else frozenset(),
        )
        for i, (ans, nm, answers) in enumerate(items)
    ]
    ood = [r for r in rs if not r.answerable and not r.near_miss]
    near = [r for r in rs if not r.answerable and r.near_miss]
    if ood:
        want = sum(1 for r in ood if not r.returned) / len(ood)
        assert m().abstention_out_of_domain(rs) == pytest.approx(want)
    else:
        with pytest.raises(ValueError, match=r".*"):
            m().abstention_out_of_domain(rs)
    if near:
        assert m().abstention_near_miss(rs) == pytest.approx(
            sum(1 for r in near if not r.returned) / len(near)
        )
    else:
        with pytest.raises(ValueError, match=r".*"):
            m().abstention_near_miss(rs)


def test_empty_input_raises() -> None:
    for fn, args in (("recall_at", ([], 6)), ("mrr_at", ([],)), ("abstention", ([],))):
        with pytest.raises(ValueError, match=r".*"):
            getattr(m(), fn)(*args)


def test_question_result_is_frozen() -> None:
    import dataclasses

    r = result("a", returned=("g",))
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.status = "no_match"


# --- the ungated ranking ----------------------------------------------------------------------


def gated_out() -> list[Any]:
    return [
        # the gate abstained although the gold section was ranked 2nd
        result("a", returned=(), ranked=("x", "g", "y")),
        # answered, gold 1st
        result("b", returned=("g", "x"), ranked=("g", "x", "y")),
        # gold ranked 5th: in the top 6, not the top 3
        result("c", returned=(), ranked=("x", "y", "z", "w", "g")),
        # gold not ranked at all
        result("d", returned=("x",), ranked=("x", "y")),
        result("u", answerable=False, returned=(), ranked=("g",)),  # not counted
    ]


def test_ungated_recall_at_k_hand_computed() -> None:
    r = gated_out()
    assert m().ungated_recall_at(r, 1) == pytest.approx(1 / 4)
    assert m().ungated_recall_at(r, 3) == pytest.approx(2 / 4)
    assert m().ungated_recall_at(r, 6) == pytest.approx(3 / 4)


def test_the_gated_metrics_ignore_ranked_and_the_ungated_ones_ignore_returned() -> None:
    r = gated_out()
    assert m().recall_at(r, 6) == pytest.approx(1 / 4)  # only "b" returned its gold chunk
    assert m().false_abstention(r) == pytest.approx(2 / 4)
    only_returned_changed = [
        result(x.id, answerable=x.answerable, returned=(), ranked=x.ranked, gold=x.gold) for x in r
    ]
    for k in (1, 3, 6):
        assert m().ungated_recall_at(only_returned_changed, k) == m().ungated_recall_at(r, k)


def test_ungated_recall_uses_only_answerable_questions_and_a_second_gold_chunk() -> None:
    r = [
        result("a", returned=(), ranked=("x", "g2"), gold=frozenset({"g1", "g2"})),
        result("u", answerable=False, ranked=("g1",)),
    ]
    assert m().ungated_recall_at(r, 1) == 0.0
    assert m().ungated_recall_at(r, 2) == 1.0


def test_ungated_recall_without_an_answerable_question_raises() -> None:
    with pytest.raises(ValueError, match=r".*"):
        m().ungated_recall_at([result("u", answerable=False)], 6)
    with pytest.raises(ValueError, match=r".*"):
        m().ungated_recall_at([], 6)


def test_breakdown_rows_carry_the_ungated_keys() -> None:
    b = m().breakdown(gated_out())
    for g in GROUPS:
        for k in UNGATED_KEYS:
            assert k in b[g], (g, k)
    assert b["all"]["ungated@1"] == pytest.approx(1 / 4)
    assert b["all"]["ungated@3"] == pytest.approx(2 / 4)
    assert b["all"]["ungated@6"] == pytest.approx(3 / 4)
    assert b["all"]["recall@6"] == pytest.approx(1 / 4)  # the gated numbers are unchanged
    assert b["near_miss"]["ungated@6"] is None  # empty denominator


def test_gates_are_still_on_the_gated_row_only() -> None:
    row = {"recall@6": 0.1, "mrr@6": 0.1, "abstention_out_of_domain": 0.1, "ungated@6": 1.0}
    assert len(m().gate_failures(row)) == 3
    ok = {"recall@6": 0.95, "mrr@6": 0.8, "abstention_out_of_domain": 0.95}
    assert m().gate_failures(ok) == []


@given(st.integers(1, 12), st.data())
@settings(max_examples=100, deadline=None)
def test_property_ungated_dominates_the_gated_recall_when_returned_is_a_ranked_prefix(
    n: int, data: st.DataObject
) -> None:
    chunks = [f"c{i}" for i in range(8)]
    rs: list[Any] = []
    for i in range(n):
        ranked = tuple(data.draw(st.lists(st.sampled_from(chunks), max_size=8, unique=True)))
        returned = ranked[: data.draw(st.integers(0, 6))] if ranked else ()
        gold = frozenset(data.draw(st.lists(st.sampled_from(chunks), min_size=1, max_size=2)))
        rs.append(result(f"q{i}", returned=returned, ranked=ranked, gold=gold))
    for k in (1, 3, 6):
        assert m().ungated_recall_at(rs, k) >= m().recall_at(rs, k) - 1e-12
    assert (
        m().ungated_recall_at(rs, 1)
        <= m().ungated_recall_at(rs, 3)
        <= (m().ungated_recall_at(rs, 6))
    )


# --- breakdown ------------------------------------------------------------------------------


def mixed() -> list[Any]:
    return [
        result("en1", returned=("g",)),
        result("en2", returned=("x",)),
        result("de1", returned=("x", "g"), lang="de"),
        result("fr1", returned=(), lang="fr", typo=True),
        result("en3", returned=("g",), typo=True),
        result("u1", answerable=False, returned=(), near_miss=True),
        result("u2", answerable=False, returned=("x",), near_miss=True, typo=True),
        result("u3", answerable=False, returned=(), lang="de"),  # out of scope
    ]


def test_breakdown_has_exactly_the_groups_and_keys() -> None:
    b = m().breakdown(mixed())
    assert tuple(b) == GROUPS
    for g in GROUPS:
        assert set(b[g]) == set(METRIC_KEYS), g


def test_breakdown_counts() -> None:
    b = m().breakdown(mixed())
    counts = {g: (b[g]["n_answerable"], b[g]["n_unanswerable"]) for g in GROUPS}
    assert counts == {
        "all": (5, 3),
        "lang=en": (3, 2),
        "lang=de": (1, 1),
        "lang=fr": (1, 0),
        "typo": (2, 1),
        "clean": (3, 2),
        "near_miss": (0, 2),
        "out_of_scope": (0, 1),
    }


def test_breakdown_values() -> None:
    b = m().breakdown(mixed())
    assert b["all"]["recall@1"] == pytest.approx(2 / 5)
    assert b["all"]["recall@3"] == pytest.approx(3 / 5)
    assert b["all"]["recall@6"] == pytest.approx(3 / 5)
    assert b["all"]["mrr@6"] == pytest.approx((1 + 0 + 0.5 + 0 + 1) / 5)
    assert b["all"]["abstention"] == pytest.approx(2 / 3)
    assert b["all"]["false_abstention"] == pytest.approx(1 / 5)
    assert b["lang=de"]["recall@1"] == 0.0
    assert b["lang=de"]["recall@3"] == 1.0
    assert b["lang=de"]["abstention"] == 1.0
    assert b["typo"]["recall@6"] == pytest.approx(1 / 2)
    assert b["typo"]["abstention"] == 0.0
    assert b["near_miss"]["abstention"] == pytest.approx(1 / 2)
    assert b["out_of_scope"]["abstention"] == 1.0


def test_breakdown_rows_split_the_abstention_by_kind() -> None:
    b = m().breakdown(mixed())
    counts = {g: (b[g]["n_out_of_domain"], b[g]["n_near_miss"]) for g in GROUPS}
    assert counts == {
        "all": (1, 2),
        "lang=en": (0, 2),
        "lang=de": (1, 0),
        "lang=fr": (0, 0),
        "typo": (0, 1),
        "clean": (1, 1),
        "near_miss": (0, 2),
        "out_of_scope": (1, 0),
    }
    assert b["all"]["abstention_out_of_domain"] == 1.0
    assert b["all"]["abstention_near_miss"] == pytest.approx(1 / 2)
    assert b["all"]["abstention"] == pytest.approx(2 / 3)  # still there
    assert b["near_miss"]["abstention_near_miss"] == pytest.approx(1 / 2)
    assert b["out_of_scope"]["abstention_out_of_domain"] == 1.0
    assert b["typo"]["abstention_near_miss"] == 0.0
    assert b["clean"]["abstention_near_miss"] == 1.0
    # an empty subset is None, not a number
    assert b["near_miss"]["abstention_out_of_domain"] is None
    assert b["out_of_scope"]["abstention_near_miss"] is None
    assert b["lang=fr"]["abstention_out_of_domain"] is None
    assert b["lang=fr"]["abstention_near_miss"] is None
    assert b["lang=en"]["abstention_out_of_domain"] is None
    assert b["typo"]["abstention_out_of_domain"] is None


def test_empty_denominator_is_none_not_a_number() -> None:
    b = m().breakdown(mixed())
    assert b["lang=fr"]["abstention"] is None
    assert b["near_miss"]["recall@6"] is None
    assert b["near_miss"]["mrr@6"] is None
    assert b["near_miss"]["false_abstention"] is None
    assert b["out_of_scope"]["recall@1"] is None
    assert b["lang=fr"]["recall@6"] == 0.0  # a real zero is a number


# --- gates ----------------------------------------------------------------------------------


def test_gates_are_the_m4_numbers_of_the_owner_ruling() -> None:
    """Gated: recall@6, MRR@6 and the abstention on out-of-domain questions only."""
    assert m().GATES == {"recall@6": 0.90, "mrr@6": 0.70, "abstention_out_of_domain": 0.90}


def test_gate_failures_names_each_metric_below_its_gate() -> None:
    ok = {"recall@6": 0.90, "mrr@6": 0.70, "abstention_out_of_domain": 0.90}
    assert m().gate_failures(ok) == []
    bad = {"recall@6": 0.89, "mrr@6": 0.5, "abstention_out_of_domain": 0.95}
    failures = m().gate_failures(bad)
    assert len(failures) == 2
    assert any("recall@6" in f for f in failures)
    assert any("mrr@6" in f for f in failures)
    assert not any("abstention" in f for f in failures)
    low = m().gate_failures({**ok, "abstention_out_of_domain": 0.89})
    assert len(low) == 1
    assert "abstention_out_of_domain" in low[0]


def test_the_overall_abstention_is_not_gated_any_more() -> None:
    row = {"recall@6": 0.95, "mrr@6": 0.8, "abstention": 0.5, "abstention_out_of_domain": 0.95}
    assert m().gate_failures(row) == []


def test_a_gated_metric_without_a_value_is_a_failure() -> None:
    row = {"recall@6": 0.95, "mrr@6": 0.8, "abstention_out_of_domain": None}
    assert len(m().gate_failures(row)) == 1


def test_the_original_abstention_gate_is_still_reported() -> None:
    assert m().ORIGINAL_ABSTENTION_GATE == 0.90
    assert m().original_abstention_gate_met({"abstention": 0.90}) is True
    assert m().original_abstention_gate_met({"abstention": 0.95}) is True
    assert m().original_abstention_gate_met({"abstention": 0.8999}) is False
    both = {"abstention": 0.5, "abstention_out_of_domain": 1.0}  # independent of the gated figure
    assert m().original_abstention_gate_met(both) is False


def test_gate_failures_accepts_a_breakdown_row_with_extra_keys() -> None:
    row = {k: 1.0 for k in METRIC_KEYS}
    assert m().gate_failures(row) == []
    row["abstention_out_of_domain"] = 0.5
    assert len(m().gate_failures(row)) == 1
    row["abstention_out_of_domain"] = 1.0
    row["abstention"] = 0.0  # reported, not gated
    assert m().gate_failures(row) == []


# --- properties -----------------------------------------------------------------------------

CHUNKS = [f"c{i}" for i in range(8)]


@st.composite
def results_strategy(draw: st.DrawFn) -> list[Any]:
    n = draw(st.integers(min_value=1, max_value=12))
    out: list[Any] = []
    for i in range(n):
        answerable = draw(st.booleans())
        returned = tuple(
            draw(st.lists(st.sampled_from(CHUNKS), max_size=6, unique=True)),
        )
        gold = (
            frozenset(draw(st.lists(st.sampled_from(CHUNKS), min_size=1, max_size=3)))
            if answerable
            else frozenset()
        )
        out.append(result(f"q{i}", answerable=answerable, returned=returned, gold=gold))
    return out


@given(results_strategy())
@settings(max_examples=200, deadline=None)
def test_recall_is_monotone_in_k_and_bounded(rs: list[Any]) -> None:
    if not any(r.answerable for r in rs):
        return
    r1, r3, r6 = (m().recall_at(rs, k) for k in (1, 3, 6))
    assert 0.0 <= r1 <= r3 <= r6 <= 1.0
    mrr = m().mrr_at(rs)
    assert 0.0 <= mrr <= r6 + 1e-12
    assert mrr >= r6 / 6 - 1e-12
    assert 0.0 <= m().false_abstention(rs) <= 1.0 - r6 + 1e-12


@given(results_strategy())
@settings(max_examples=100, deadline=None)
def test_abstention_bounded_and_complementary(rs: list[Any]) -> None:
    un = [r for r in rs if not r.answerable]
    if not un:
        return
    a = m().abstention(rs)
    assert 0.0 <= a <= 1.0
    assert math.isclose(a, sum(1 for r in un if r.returned == ()) / len(un))


@given(results_strategy(), st.data())
@settings(max_examples=100, deadline=None)
def test_adding_a_gold_hit_never_lowers_recall(rs: list[Any], data: st.DataObject) -> None:
    answerable = [i for i, r in enumerate(rs) if r.answerable]
    if not answerable:
        return
    i = data.draw(st.sampled_from(answerable))
    before = rs[i]
    gold_chunk = sorted(before.gold)[0]
    if gold_chunk in before.returned:
        return
    returned = (*before.returned[:5], gold_chunk)
    after = result(
        before.id, returned=returned, gold=before.gold, lang=before.lang, typo=before.typo
    )
    new = [*rs[:i], after, *rs[i + 1 :]]
    for k in (1, 3, 6):
        assert m().recall_at(new, k) >= m().recall_at(rs, k) - 1e-12
    assert m().mrr_at(new) >= m().mrr_at(rs) - 1e-12


@given(results_strategy())
@settings(max_examples=100, deadline=None)
def test_breakdown_all_matches_the_functions(rs: list[Any]) -> None:
    b = m().breakdown(rs)["all"]
    if any(r.answerable for r in rs):
        assert b["recall@6"] == pytest.approx(m().recall_at(rs, 6))
        assert b["mrr@6"] == pytest.approx(m().mrr_at(rs))
    else:
        assert b["recall@6"] is None
    if any(not r.answerable for r in rs):
        assert b["abstention"] == pytest.approx(m().abstention(rs))
    else:
        assert b["abstention"] is None
