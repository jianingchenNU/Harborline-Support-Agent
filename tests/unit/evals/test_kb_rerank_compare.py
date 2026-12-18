"""`evals.kb.rerank_compare`: the 100-pair equivalence check of the CPU (ONNX) reranker against
the official weights (M4.4, owner ruling 2026-12-18).

"keep a make target that re-runs the 100-pair comparison against the official weights so the
equivalence can be re-checked." The TEI calls are not tested here (no network); the pure part
is: which pairs are compared, the largest score difference, and the verdict.

Pairs are (question text, reranker input text) with the question drawn from the DEV split only;
the module must not load the held-out split.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.embedder import REPO_ROOT
from fakes.kb_cache import corpus_chunks, kb_module, load_questions, rerank_texts


def mod() -> Any:
    return kb_module("rerank_compare")


def dev_questions() -> list[dict[str, Any]]:
    return load_questions("dev")


def sample(n: int = 100, seed: int = 7) -> list[tuple[str, str]]:
    return list(
        mod().sample_pairs(dev_questions(), corpus_chunks(published_only=True), n=n, seed=seed)
    )


# --- sampling ---------------------------------------------------------------------------------


def test_returns_n_pairs_of_a_dev_question_and_a_rerank_text() -> None:
    pairs = sample(100)
    assert len(pairs) == 100
    questions = {q["question"] for q in dev_questions()}
    texts = set(rerank_texts().values())
    for question, text in pairs:
        assert question in questions
        assert text in texts  # the reranker input of a published chunk, not its full content


def test_pairs_are_distinct() -> None:
    pairs = sample(100)
    assert len(set(pairs)) == 100


def test_sampling_is_deterministic_for_one_seed_and_varies_with_the_seed() -> None:
    assert sample(100, seed=1) == sample(100, seed=1)
    assert sample(100, seed=1) != sample(100, seed=2)


def test_n_is_respected() -> None:
    assert len(sample(5)) == 5
    assert len(sample(1)) == 1


def test_asking_for_more_pairs_than_exist_is_an_error() -> None:
    qs, chunks = dev_questions()[:2], corpus_chunks(published_only=True)[:3]
    with pytest.raises(ValueError, match=r".*"):
        mod().sample_pairs(qs, chunks, n=7, seed=1)  # only 2 x 3 = 6 pairs exist
    with pytest.raises(ValueError, match=r".*"):
        mod().sample_pairs([], chunks, n=1, seed=1)


def test_pairs_come_from_the_given_questions_only() -> None:
    """The caller decides the split: with 3 questions, only these 3 appear."""
    qs = dev_questions()[:3]
    pairs = mod().sample_pairs(qs, corpus_chunks(published_only=True), n=30, seed=3)
    assert {q for q, _ in pairs} <= {q["question"] for q in qs}


def test_the_module_never_loads_the_held_out_split() -> None:
    src = Path(mod().__file__).read_text("utf-8")
    assert "test.jsonl" not in src
    assert not re.search(r"""load_questions\(\s*["']test["']""", src)
    assert not re.search(r"""["']test["']""", src)


# --- difference and verdict ---------------------------------------------------------------------


def test_tolerance_is_0_001() -> None:
    assert mod().TOLERANCE == 0.001


def test_max_abs_diff_hand_computed() -> None:
    assert mod().max_abs_diff([0.1, 0.5, 0.9], [0.1, 0.4, 0.9]) == pytest.approx(0.1)
    assert mod().max_abs_diff([0.2], [0.5]) == pytest.approx(0.3)  # the sign does not matter
    assert mod().max_abs_diff([0.5, 0.5], [0.5, 0.5]) == 0.0


@pytest.mark.parametrize(("a", "b"), [([], []), ([0.1], [0.1, 0.2]), ([0.1, 0.2], [0.1])])
def test_max_abs_diff_rejects_empty_or_unequal_input(a: list[float], b: list[float]) -> None:
    with pytest.raises(ValueError, match=r".*"):
        mod().max_abs_diff(a, b)


@given(st.lists(st.tuples(st.floats(0, 1), st.floats(0, 1)), min_size=1, max_size=40))
@settings(max_examples=200, deadline=None)
def test_property_max_abs_diff_is_symmetric_and_the_largest_pairwise_difference(
    pairs: list[tuple[float, float]],
) -> None:
    a, b = [p[0] for p in pairs], [p[1] for p in pairs]
    d = mod().max_abs_diff(a, b)
    assert d == mod().max_abs_diff(b, a)
    assert d == max(abs(x - y) for x, y in pairs)
    assert d >= 0.0


def test_verdict_is_a_boolean_against_the_tolerance() -> None:
    assert mod().verdict(0.0) is True
    assert mod().verdict(0.00017) is True  # the difference the owner was told about
    assert mod().verdict(0.001) is True  # at the tolerance still equivalent
    assert mod().verdict(0.0010001) is False
    assert mod().verdict(0.2) is False


# --- command line and Makefile --------------------------------------------------------------------


def test_cli_help_exits_zero() -> None:
    p = subprocess.run(
        [sys.executable, "-m", "evals.kb.rerank_compare", "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert p.returncode == 0, p.stderr[-500:]
    assert "usage" in p.stdout.lower()


def test_make_kb_rerank_compare_runs_the_module() -> None:
    p = subprocess.run(
        ["make", "-n", "kb-rerank-compare"],  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p.returncode == 0, p.stderr
    assert "evals.kb.rerank_compare" in p.stdout
    assert "ANTHROPIC" not in p.stdout


def test_make_help_lists_the_target() -> None:
    text = (REPO_ROOT / "Makefile").read_text("utf-8")
    assert re.search(r"^kb-rerank-compare:.*##", text, re.MULTILINE)
