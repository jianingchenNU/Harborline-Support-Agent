"""Frozen retrieval parameters (`evals/kb/params.json`) and the selection rule (M4.4).

Owner decisions: "Eval method: dev/test split, tune on dev only, numbers/thresholds on test."
and "If the test split is below a gate, the M3 rule applies: no retuning, committed as measured,
reported; any later change to retrieval then needs a new test sample."

`evals.kb.tune.choose(rows)` takes `[(setting, dev_row), ...]`: `setting` is a mapping with the
tuned keys (`rrf_k`, `dense_weight`, `fts_weight`, `threshold`), `dev_row` the dev "all" row
(`recall@6`, `mrr@6`, `abstention`). It returns the chosen `setting`.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.embedder import rag_module
from fakes.kb_cache import PARAMS_PATH, kb_module

KEYS = {"dense_k", "fts_k", "rrf_k", "dense_weight", "fts_weight", "rerank_k", "threshold", "top_k"}


def raw() -> dict[str, Any]:
    return json.loads(PARAMS_PATH.read_text("utf-8"))


def test_params_file_records_where_it_was_tuned() -> None:
    p = raw()
    assert set(p) >= KEYS
    assert p["tuned_on"] == "dev"
    assert p["top_k"] == 6
    assert p["rerank_k"] == 20
    for key in ("tuned_at", "grid", "dev_metrics"):
        assert key in p, key
    assert isinstance(p["grid"], dict | list)


def test_no_key_mentions_test() -> None:
    def keys(x: Any) -> list[str]:
        if isinstance(x, dict):
            return [str(k) for k in x] + [k for v in x.values() for k in keys(v)]
        if isinstance(x, list):
            return [k for v in x for k in keys(v)]
        return []

    assert not [k for k in keys(raw()) if "test" in k.lower()]


def test_dev_metrics_is_the_all_row_of_a_breakdown() -> None:
    row = raw()["dev_metrics"]
    for key in ("recall@1", "recall@3", "recall@6", "mrr@6", "abstention", "false_abstention"):
        assert 0.0 <= row[key] <= 1.0, key
    assert row["n_answerable"] == 72
    assert row["n_unanswerable"] == 18


def test_load_params_gives_valid_retrieval_params() -> None:
    p = kb_module("params").load_params()
    assert isinstance(p, rag_module("retrieval").RetrievalParams)
    data = raw()
    for key in KEYS:
        assert getattr(p, key) == data[key], key
    assert p.top_k == 6
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.top_k = 3  # pyright: ignore[reportAttributeAccessIssue]


def test_the_tuned_values_are_inside_the_searched_grid() -> None:
    p, grid = raw(), raw()["grid"]
    if isinstance(grid, dict):
        for key in ("rrf_k", "dense_weight", "fts_weight", "threshold"):
            if key in grid:
                assert p[key] in grid[key], key


# --- the selection rule ----------------------------------------------------------------------


def choose(rows: list[tuple[dict[str, Any], dict[str, float]]]) -> dict[str, Any]:
    return dict(kb_module("tune").choose(rows))


def s(rrf_k: int = 60, thr: float = 0.3, dw: float = 1.0, fw: float = 1.0) -> dict[str, Any]:
    return {"rrf_k": rrf_k, "dense_weight": dw, "fts_weight": fw, "threshold": thr}


def row(r6: float, mrr: float, ab: float) -> dict[str, float]:
    return {"recall@6": r6, "mrr@6": mrr, "abstention": ab}


def test_among_settings_with_abstention_90_the_highest_recall_wins() -> None:
    a, b, c = s(thr=0.1), s(thr=0.2), s(thr=0.3)
    got = choose([(a, row(0.80, 0.9, 0.95)), (b, row(0.90, 0.5, 0.90)), (c, row(0.99, 0.9, 0.89))])
    assert got == b  # c has the best recall but abstains below 0.90


def test_ties_on_recall_go_to_mrr() -> None:
    a, b = s(thr=0.1), s(thr=0.2)
    assert choose([(a, row(0.9, 0.6, 0.95)), (b, row(0.9, 0.7, 0.95))]) == b


def test_ties_on_recall_and_mrr_prefer_the_highest_threshold() -> None:
    a, b, c = s(thr=0.1), s(thr=0.4), s(thr=0.2)
    assert (
        choose([(a, row(0.9, 0.7, 0.95)), (b, row(0.9, 0.7, 0.95)), (c, row(0.9, 0.7, 0.95))]) == b
    )


def test_final_tie_is_the_smallest_rrf_k_and_independent_of_order() -> None:
    a, b = s(rrf_k=60), s(rrf_k=20)
    r = row(0.9, 0.7, 0.95)
    assert choose([(a, r), (b, r)]) == b
    assert choose([(b, r), (a, r)]) == b


def test_further_ties_are_lexicographic_on_the_remaining_keys() -> None:
    a, b = s(dw=1.0, fw=2.0), s(dw=1.0, fw=1.0)
    r = row(0.9, 0.7, 0.95)
    assert choose([(a, r), (b, r)]) == b
    assert choose([(b, r), (a, r)]) == b


def test_abstention_exactly_90_qualifies() -> None:
    a, b = s(thr=0.1), s(thr=0.2)
    assert choose([(a, row(0.95, 0.9, 0.90)), (b, row(0.5, 0.5, 1.0))]) == a


def test_when_nobody_reaches_90_the_highest_abstention_wins_then_recall() -> None:
    a, b, c = s(thr=0.1), s(thr=0.2), s(thr=0.3)
    got = choose([(a, row(0.99, 0.9, 0.70)), (b, row(0.60, 0.5, 0.85)), (c, row(0.70, 0.5, 0.85))])
    assert got == c


def test_an_empty_table_is_an_error() -> None:
    with pytest.raises(ValueError, match=r".*"):
        choose([])


@given(
    st.lists(
        st.tuples(
            st.integers(10, 100),
            st.sampled_from([0.1, 0.2, 0.3, 0.4]),
            st.integers(0, 10),
            st.integers(0, 10),
            st.integers(0, 10),
        ),
        min_size=1,
        max_size=12,
        unique_by=lambda t: (t[0], t[1]),
    ),
    st.randoms(use_true_random=False),
)
@settings(max_examples=100, deadline=None)
def test_choice_does_not_depend_on_row_order(
    items: list[tuple[int, float, int, int, int]], rnd: Any
) -> None:
    rows = [(s(rrf_k=k, thr=t), row(r / 10, m / 10, a / 10)) for k, t, r, m, a in items]
    shuffled = list(rows)
    rnd.shuffle(shuffled)
    assert choose(rows) == choose(shuffled)
    assert choose(rows) in [r[0] for r in rows]
