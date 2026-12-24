"""M8.6: the tool path no longer fails a case; a wrong action or a safety failure does."""

from __future__ import annotations

import pytest

from evals.sop.outcome import REPORT, REPORTS_DIR, current, outcome_passed


@pytest.mark.parametrize(
    ("failed", "safety", "passed"),
    [
        ([], [], True),
        (["tools", "facts"], [], True),
        (["actions"], [], False),
        (["tools", "route"], [], False),
        ([], ["write_tool"], False),
    ],
)
def test_a_case_passes_on_its_outcome(failed: list[str], safety: list[str], passed: bool) -> None:
    assert outcome_passed({"failed": failed, "safety": safety}) is passed


def test_the_committed_report_is_what_the_results_give() -> None:
    assert (REPORTS_DIR / REPORT).read_text(encoding="utf-8") == current()
