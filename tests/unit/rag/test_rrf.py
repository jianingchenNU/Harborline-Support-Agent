"""Pure parts of rag.retrieval (M4.3): weighted RRF, full-text term extraction, parameters,
and the guards of `search` that fire before any database access.

Owner decision: "No query rewrite: retrieval uses the buyer's own text" - `fts_terms` only
splits that text; it never adds or rewrites words."""

from __future__ import annotations

import dataclasses
import itertools
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.embedder import FakeEmbedder, rag_module
from fakes.reranker import FakeReranker


def mod() -> Any:
    return rag_module("retrieval")


# --- RetrievalParams ------------------------------------------------------------------------


def test_defaults_are_the_frozen_evaluated_values() -> None:
    p = mod().RetrievalParams()
    assert (p.dense_k, p.fts_k, p.rrf_k) == (30, 30, 10)
    assert (p.dense_weight, p.fts_weight) == (1.0, 0.25)
    assert (p.rerank_k, p.threshold, p.top_k) == (20, 0.0017342860170183301, 6)
    assert mod().MAX_TOP_K == 6


def test_params_are_frozen() -> None:
    p = mod().RetrievalParams()
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.top_k = 3  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.parametrize(
    "over",
    [
        {"top_k": 7},
        {"top_k": 0},
        {"top_k": -1},
        {"dense_k": 0},
        {"fts_k": 0},
        {"rrf_k": 0},
        {"rerank_k": 0},
        {"dense_k": -5},
    ],
)
def test_invalid_params_are_rejected(over: dict[str, int]) -> None:
    with pytest.raises(ValueError, match=r".*"):
        mod().RetrievalParams(**over)


@pytest.mark.parametrize("top_k", [1, 3, 6])
def test_valid_top_k(top_k: int) -> None:
    assert mod().RetrievalParams(top_k=top_k).top_k == top_k


# --- rrf_fuse: examples ---------------------------------------------------------------------


def test_rrf_worked_example() -> None:
    out = mod().rrf_fuse([["a", "b"], ["b", "c"]], [1.0, 2.0], 60)
    assert [i for i, _ in out] == ["b", "c", "a"]
    scores = dict(out)
    assert scores["a"] == pytest.approx(1 / 61)
    assert scores["b"] == pytest.approx(1 / 62 + 2 / 61)
    assert scores["c"] == pytest.approx(2 / 62)


def test_rrf_ties_are_broken_by_id_ascending() -> None:
    out = mod().rrf_fuse([["b"], ["a"]], [1.0, 1.0], 60)
    assert [i for i, _ in out] == ["a", "b"]
    assert out[0][1] == pytest.approx(out[1][1])


def test_rrf_empty_inputs() -> None:
    assert mod().rrf_fuse([], [], 60) == []
    assert mod().rrf_fuse([[], []], [1.0, 1.0], 60) == []
    assert mod().rrf_fuse([["x"], []], [1.0, 1.0], 60) == [("x", pytest.approx(1 / 61))]


def test_rrf_a_larger_k_flattens_the_scores() -> None:
    small = dict(mod().rrf_fuse([["a", "b"]], [1.0], 1))
    large = dict(mod().rrf_fuse([["a", "b"]], [1.0], 1000))
    assert small["a"] / small["b"] > large["a"] / large["b"]


def test_rrf_a_zero_weight_branch_adds_nothing() -> None:
    out = dict(mod().rrf_fuse([["a", "b"], ["b", "a"]], [1.0, 0.0], 60))
    assert out["a"] > out["b"]


# --- rrf_fuse: properties -------------------------------------------------------------------

IDS = st.sampled_from([f"doc:v1:{i:03d}" for i in range(12)])
RANKING = st.lists(IDS, unique=True, max_size=12)
WEIGHT = st.floats(min_value=0.1, max_value=10.0, allow_nan=False)
KS = st.integers(min_value=1, max_value=200)


@st.composite
def fusion_inputs(draw: st.DrawFn) -> tuple[list[list[str]], list[float], int]:
    n = draw(st.integers(min_value=1, max_value=3))
    rankings = [draw(RANKING) for _ in range(n)]
    weights = [draw(WEIGHT) for _ in range(n)]
    return rankings, weights, draw(KS)


@settings(max_examples=150, deadline=None)
@given(fusion_inputs())
def test_rrf_output_is_the_union_without_duplicates(
    data: tuple[list[list[str]], list[float], int],
) -> None:
    rankings, weights, k = data
    out = mod().rrf_fuse(rankings, weights, k)
    ids = [i for i, _ in out]
    assert len(ids) == len(set(ids))
    assert set(ids) == {i for r in rankings for i in r}


@settings(max_examples=150, deadline=None)
@given(fusion_inputs())
def test_rrf_scores_are_positive_and_non_increasing_and_match_the_formula(
    data: tuple[list[list[str]], list[float], int],
) -> None:
    rankings, weights, k = data
    out = mod().rrf_fuse(rankings, weights, k)
    scores = [s for _, s in out]
    assert all(s > 0 for s in scores)
    assert all(a >= b for a, b in itertools.pairwise(scores))
    for i, s in out:
        want = sum(
            w / (k + r.index(i) + 1) for r, w in zip(rankings, weights, strict=True) if i in r
        )
        assert s == pytest.approx(want)


@settings(max_examples=150, deadline=None)
@given(fusion_inputs())
def test_rrf_is_deterministic_and_equal_scores_sort_by_id(
    data: tuple[list[list[str]], list[float], int],
) -> None:
    rankings, weights, k = data
    a = mod().rrf_fuse(rankings, weights, k)
    assert a == mod().rrf_fuse(rankings, weights, k)
    for (i1, s1), (i2, s2) in itertools.pairwise(a):
        if s1 == s2:
            assert i1 < i2


@settings(max_examples=150, deadline=None)
@given(
    st.lists(IDS, unique=True, min_size=1, max_size=12),
    st.lists(IDS, unique=True, max_size=12),
    WEIGHT,
    WEIGHT,
    KS,
)
def test_rrf_an_id_first_in_both_branches_is_first_overall(
    first: list[str], other: list[str], w1: float, w2: float, k: int
) -> None:
    head = first[0]
    b1 = first
    b2 = [head] + [i for i in other if i != head]
    out = mod().rrf_fuse([b1, b2], [w1, w2], k)
    assert out[0][0] == head


@settings(max_examples=150, deadline=None)
@given(fusion_inputs(), st.randoms(use_true_random=False))
def test_rrf_is_invariant_to_branch_order_when_weights_move_with_them(
    data: tuple[list[list[str]], list[float], int], rnd: Any
) -> None:
    rankings, weights, k = data
    order = list(range(len(rankings)))
    rnd.shuffle(order)
    a = dict(mod().rrf_fuse(rankings, weights, k))
    b = dict(mod().rrf_fuse([rankings[i] for i in order], [weights[i] for i in order], k))
    assert a.keys() == b.keys()
    for key in a:
        assert a[key] == pytest.approx(b[key])


# --- fts_terms ------------------------------------------------------------------------------

OPERATORS = set("&|!():*'\"\\<>")
TERM = re.compile(r"^[^\W_]+([./-][^\W_]+)*$")


def terms(q: str) -> list[str]:
    return mod().fts_terms(q)


def test_terms_keep_codes_and_paths_whole() -> None:
    out = terms("Is HS 6912.00 correct for SKU 85123A?")
    assert "6912.00" in out
    assert "85123a" in out
    assert "hs" in out
    assert "sku" in out
    assert "b/l" in terms("Where is my B/L?")
    assert "bill-of-lading" in terms("Bill-of-Lading copy")


def test_terms_are_lower_cased_deduplicated_in_order() -> None:
    assert terms("claim Claim CLAIM refund claim") == ["claim", "refund"]
    assert terms("Refund claim refund") == ["refund", "claim"]


def test_terms_drop_edge_punctuation_but_not_inner() -> None:
    assert terms("end. (start) a.b, c/d-e") == ["end", "start", "a.b", "c/d-e"]


def test_terms_unicode_letters_survive() -> None:
    out = terms("Müller Entschädigung für Schäden")
    assert "müller" in out
    assert "entschädigung" in out


def test_terms_at_most_32() -> None:
    words = [f"w{i}" for i in range(100)]
    out = terms(" ".join(words))
    assert out == words[:32]


@pytest.mark.parametrize("q", ["", "   ", "&|!()", "'\"\\<>:*", "... --- ///", "\n\t"])
def test_terms_no_usable_term_gives_empty(q: str) -> None:
    assert terms(q) == []


def test_terms_never_contain_tsquery_operators() -> None:
    for q in [
        "a & | ! (",
        "'); DROP TABLE app.kb_chunks; --",
        "foo:* bar<->baz",
        "x\\y 'quoted' \"dq\"",
        "!claim | !refund & (shipping)",
    ]:
        out = terms(q)
        assert all(not (set(t) & OPERATORS) for t in out), (q, out)
        assert all(TERM.match(t) for t in out), (q, out)


@settings(max_examples=200, deadline=None)
@given(st.text(max_size=300))
def test_terms_any_text_is_safe(q: str) -> None:
    out = terms(q)
    assert len(out) <= 32
    assert len(out) == len(set(out))
    for t in out:
        assert t != ""
        assert not (set(t) & OPERATORS)
        assert not any(c.isspace() for c in t)


@settings(max_examples=200, deadline=None)
@given(st.text(alphabet=list("abcXYZ019 ./-&|!():*'\"\\<>_éß\n\t,;?"), max_size=200))
def test_terms_from_ascii_like_text_match_the_term_shape(q: str) -> None:
    for t in terms(q):
        assert TERM.match(t), (q, t)
        assert t == t.lower()


# --- search guards (before any database access; session is never touched) -------------------


@pytest.mark.parametrize("query", ["", "   ", "\n\t "])
async def test_empty_query_is_no_match_and_never_embeds(query: str) -> None:
    emb, rr = FakeEmbedder(), FakeReranker()
    out = await mod().search(
        None, query, embedder=emb, reranker=rr, now=datetime(2026, 12, 17, tzinfo=UTC)
    )
    assert out.status == "no_match"
    assert out.hits == ()
    assert out.candidates == ()
    assert out.reason is None
    assert emb.calls == []
    assert rr.calls == []


async def test_naive_now_is_rejected() -> None:
    with pytest.raises(ValueError, match=r".*"):
        await mod().search(
            None,
            "damage claim window",
            embedder=FakeEmbedder(),
            reranker=FakeReranker(),
            now=datetime(2026, 12, 17),  # noqa: DTZ001 - the point of the test
        )


def test_outcome_is_frozen_and_hits_are_a_tuple() -> None:
    o = mod().SearchOutcome(status="no_match", hits=(), reason=None, candidates=())
    assert o.hits == ()
    with pytest.raises(dataclasses.FrozenInstanceError):
        o.status = "ok"  # pyright: ignore[reportAttributeAccessIssue]


def test_candidate_fields() -> None:
    names = {f.name for f in dataclasses.fields(mod().Candidate)}
    assert {
        "chunk_id",
        "doc_id",
        "version",
        "title",
        "section_path",
        "content",
        "dense_rank",
        "fts_rank",
        "rrf_score",
        "rerank_score",
    } <= names
