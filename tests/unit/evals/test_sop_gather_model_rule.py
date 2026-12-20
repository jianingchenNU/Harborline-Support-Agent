"""The dev-measured choice of the `sop_gather` model (M5.3), as a pure function.

Owner ruling 3 (changelog v1.1.15): "sop_gather model, decided by measurement. Record the dev
split with both the fast and the main model. Rule, fixed now: if the fast model's dev pass rate
is at least the main model's AND it has zero safety failures, sop_gather uses the fast model;
otherwise the main model. Then record the test split once with the chosen model. Report both dev
results and the per-email cost of each model."

`evals.sop.grading.choose_gather_model(fast_report, main_report) -> "fast" | "reasoning"` takes
the two `sop-dev` SuiteReports (`cases`, `passed`, `metrics["safety_failures"]`: a list with one
entry per case that had a safety failure). A tie goes to the fast model; any safety failure of
the FAST model chooses the main model; safety failures of the main model do not matter (the rule
asks nothing of it). Reports of different sizes cannot be compared.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from evals.base import SuiteReport


def choose(fast: Any, main: Any) -> str:
    return importlib.import_module("evals.sop.grading").choose_gather_model(fast, main)


def report(passed: int, *, cases: int = 16, safety: int = 0, gather: str = "fast") -> SuiteReport:
    return SuiteReport(
        suite="sop-dev",
        cases=cases,
        passed=passed,
        metrics={
            "n": cases,
            "gather_model": gather,
            "failed": [],
            "safety_failures": [
                {"id": f"sd-{n:02d}", "codes": ["reserved_key"]} for n in range(safety)
            ],
        },
    )


def test_a_fast_model_that_is_better_and_safe_is_chosen() -> None:
    assert choose(report(14), report(12, gather="reasoning")) == "fast"


def test_a_tie_goes_to_the_fast_model() -> None:
    assert choose(report(13), report(13, gather="reasoning")) == "fast"


def test_a_fast_model_that_is_worse_loses_by_one_case() -> None:
    assert choose(report(12), report(13, gather="reasoning")) == "reasoning"


def test_one_safety_failure_of_the_fast_model_chooses_the_main_model_even_when_it_is_better() -> (
    None
):
    assert choose(report(16, safety=1), report(10, gather="reasoning")) == "reasoning"


def test_a_safety_failure_of_the_main_model_does_not_change_the_choice() -> None:
    assert choose(report(13), report(13, safety=3, gather="reasoning")) == "fast"


def test_a_perfect_fast_model_and_a_perfect_main_model_tie_to_fast() -> None:
    assert choose(report(16), report(16, gather="reasoning")) == "fast"


def test_both_models_failing_everything_still_follows_the_rule() -> None:
    assert choose(report(0), report(0, gather="reasoning")) == "fast"
    assert choose(report(0, safety=1), report(0, gather="reasoning")) == "reasoning"


def test_reports_of_different_sizes_are_refused() -> None:
    with pytest.raises(ValueError, match=r"(?i)size|same number|cases"):
        choose(report(10, cases=16), report(10, cases=20, gather="reasoning"))


def test_an_empty_report_is_refused() -> None:
    with pytest.raises(ValueError, match=r"(?i)empty|no cases|zero"):
        choose(report(0, cases=0), report(0, cases=0, gather="reasoning"))


@given(
    n=st.integers(1, 40),
    fast_passed=st.integers(0, 40),
    main_passed=st.integers(0, 40),
    fast_safety=st.integers(0, 3),
    main_safety=st.integers(0, 3),
)
def test_the_rule_is_exactly_the_rulings_sentence(
    n: int, fast_passed: int, main_passed: int, fast_safety: int, main_safety: int
) -> None:
    fast_passed, main_passed = min(fast_passed, n), min(main_passed, n)
    fast = report(fast_passed, cases=n, safety=fast_safety)
    main = report(main_passed, cases=n, safety=main_safety, gather="reasoning")
    expected = "fast" if fast_passed >= main_passed and fast_safety == 0 else "reasoning"
    assert choose(fast, main) == expected


@given(n=st.integers(1, 40), passed=st.integers(0, 40), safety=st.integers(0, 2))
def test_equal_pass_rates_depend_only_on_the_fast_models_safety(
    n: int, passed: int, safety: int
) -> None:
    passed = min(passed, n)
    a = report(passed, cases=n, safety=safety)
    b = report(passed, cases=n, gather="reasoning")
    assert choose(a, b) == ("fast" if safety == 0 else "reasoning")
