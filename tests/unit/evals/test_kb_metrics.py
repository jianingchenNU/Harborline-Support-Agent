"""`evals.kb.metrics` (M4.4): pure retrieval metrics on kb_search's final output.

Owner decisions: "Metrics are computed on kb_search's final output, after the threshold and the
cap of 6. Report in addition: false abstention on answerable questions, and every metric broken
down by language (English, German, French) and by typo / clean. The gates stay on the overall
test numbers." and "it reports recall@1 and recall@3 beside recall@6".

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

from fakes.kb_cache import GROUPS, METRIC_KEYS, kb_module, result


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


def test_empty_input_raises() -> None:
    for fn, args in (("recall_at", ([], 6)), ("mrr_at", ([],)), ("abstention", ([],))):
        with pytest.raises(ValueError, match=r".*"):
            getattr(m(), fn)(*args)


def test_question_result_is_frozen() -> None:
    import dataclasses

    r = result("a", returned=("g",))
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.status = "no_match"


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


def test_empty_denominator_is_none_not_a_number() -> None:
    b = m().breakdown(mixed())
    assert b["lang=fr"]["abstention"] is None
    assert b["near_miss"]["recall@6"] is None
    assert b["near_miss"]["mrr@6"] is None
    assert b["near_miss"]["false_abstention"] is None
    assert b["out_of_scope"]["recall@1"] is None
    assert b["lang=fr"]["recall@6"] == 0.0  # a real zero is a number


# --- gates ----------------------------------------------------------------------------------


def test_gates_are_the_eval_md_numbers() -> None:
    assert m().GATES == {"recall@6": 0.90, "mrr@6": 0.70, "abstention": 0.90}


def test_gate_failures_names_each_metric_below_its_gate() -> None:
    ok = {"recall@6": 0.90, "mrr@6": 0.70, "abstention": 0.90}
    assert m().gate_failures(ok) == []
    bad = {"recall@6": 0.89, "mrr@6": 0.5, "abstention": 0.95}
    failures = m().gate_failures(bad)
    assert len(failures) == 2
    assert any("recall@6" in f for f in failures)
    assert any("mrr@6" in f for f in failures)
    assert not any("abstention" in f for f in failures)


def test_gate_failures_accepts_a_breakdown_row_with_extra_keys() -> None:
    row = {k: 1.0 for k in METRIC_KEYS}
    assert m().gate_failures(row) == []
    row["abstention"] = 0.5
    assert len(m().gate_failures(row)) == 1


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
