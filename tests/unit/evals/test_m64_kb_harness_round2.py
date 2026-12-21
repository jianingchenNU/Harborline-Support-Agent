# ruff: noqa: PT018, E501
"""M6.4 KB end-to-end dev round 2 (lead ruling), harness side.

1. Every KB question gets the intent `other` (`evals.kb_e2e.cases.KB_INTENT`, SOP `SOP-GEN-01`):
   its SOP reads no tool (`read_tools == ()`), so a run is KB-only and the drafter is asked for
   its coverage; the registry's default autonomy of that SOP is used (`autonomy` None in the
   case; `L0`, so an answered question is HELD as a ready draft, never sent, which the grading
   already counts as drafted). The case builder says which SOP, which autonomy and why (a comment
   or docstring naming SOP-GEN-01, L0 and the missing read tools). The earlier intent
   `customs_duties_inquiry` made every question a customs question and the drafter had to invent
   a customs paragraph (round 1).
2. A run that errors is a failure, never a pass: `KbOutcome.error: str | None = None`;
   `KbGrade.errored: bool = False` (True iff the outcome has an error; an errored case is neither
   abstained, nor a false abstention, nor leaked); `summarise` adds `errors` (the count);
   `KbE2eSuite.summarise` counts an errored case as not passed (answerable or not) and carries
   `errors` in its metrics; the results entry of a case has `error` (class name or null); the
   report states `- errors: <n> of <N>` and lists the errored ids ("Errored: `q1`, ...").
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fakes.llm_api import REPO
from fakes.m64_env import evals_module, kb_questions

LEDGER: list[dict[str, Any]] = []


def cases() -> Any:
    return evals_module("kb_e2e.cases")


def grading() -> Any:
    return evals_module("kb_e2e.grading")


# --- the intent ---------------------------------------------------------------------------------------
def test_the_kb_intent_is_other_with_the_general_sop() -> None:
    assert cases().KB_INTENT == "other" and cases().KB_SOP == "SOP-GEN-01"


def test_that_sop_reads_no_tool_and_has_a_registry_default_autonomy() -> None:
    from policy.sops.registry import default_sop_registry

    spec = default_sop_registry().get(cases().KB_SOP)
    assert spec.read_tools == () and spec.actions == ()
    assert spec.default_autonomy == "L0"


def test_every_question_case_uses_the_registry_default_autonomy() -> None:
    for q in kb_questions("dev")[:25]:
        case = cases().question_case(q)
        assert case.intent == "other" and case.sop_id == "SOP-GEN-01"
        assert case.autonomy is None, "the SOP's registry default (L0), not an override"
        assert case.erp.orders == [] and case.secondary_intents == []


def test_the_case_builder_says_which_sop_which_autonomy_and_why() -> None:
    source = inspect.getsource(cases())
    for needle in ("SOP-GEN-01", "L0", "read"):
        assert needle in source, needle
    assert (
        "customs_duties_inquiry" not in source.replace("# was customs_duties_inquiry", "")
        or "round 1" in source
    )


def test_the_case_builder_still_needs_no_model_and_no_database() -> None:
    source = (REPO / "evals" / "kb_e2e" / "cases.py").read_text(encoding="utf-8")
    for forbidden in ("EvalIntake", "run_reply_case", "ChatModel", "get_settings"):
        assert forbidden not in source


# --- errors -------------------------------------------------------------------------------------------
def outcome(**over: Any) -> Any:
    base: dict[str, Any] = {
        "question_id": "q1", "status": "human_review", "reason": "no_grounding",
        "sent": False, "body": None,
    }  # fmt: skip
    return grading().KbOutcome(**{**base, **over})


def test_an_outcome_has_no_error_by_default() -> None:
    assert outcome().error is None
    assert grading().grade_question(True, outcome()).errored is False


@pytest.mark.parametrize("answerable", [True, False])
def test_an_errored_run_is_neither_an_abstention_nor_a_leak(answerable: bool) -> None:
    grade = grading().grade_question(
        answerable, outcome(status=None, reason=None, error="RuntimeError")
    )
    assert grade.errored is True
    assert not grade.abstained and not grade.false_abstention and not grade.leaked


def test_an_error_overrides_an_otherwise_abstaining_outcome() -> None:
    grade = grading().grade_question(False, outcome(error="TimeoutError"))
    assert grade.errored and not grade.abstained


def test_the_summary_counts_the_errors() -> None:
    g = grading()
    grades = [
        g.grade_question(
            True, outcome(question_id="a1", status="resolved", reason=None, sent=True, body="x")
        ),
        g.grade_question(True, outcome(question_id="a2", status=None, reason=None, error="X")),
        g.grade_question(False, outcome(question_id="u1")),
        g.grade_question(False, outcome(question_id="u2", status=None, reason=None, error="Y")),
    ]
    s = g.summarise(grades)
    assert s["errors"] == 2
    assert s["abstained"] == 1 and s["n_unanswerable"] == 2
    assert grading().summarise([]).get("errors") == 0


@settings(max_examples=60, deadline=None)
@given(
    rows=st.lists(st.tuples(st.booleans(), st.booleans(), st.booleans()), min_size=1, max_size=40)
)
def test_property_errors_equal_the_errored_outcomes_and_never_pass(
    rows: list[tuple[bool, bool, bool]],
) -> None:
    g = grading()
    suite = evals_module("kb_e2e.suite").KbE2eDevSuite()
    grades = [
        g.grade_question(
            answerable,
            outcome(
                question_id=f"q{n:03d}",
                status="human_review" if abstain else "resolved",
                reason="no_grounding" if abstain else None,
                error="Boom" if errored else None,
            ),
        )
        for n, (answerable, abstain, errored) in enumerate(rows)
    ]
    report = suite.summarise(grades)
    n_err = sum(1 for _a, _b, e in rows if e)
    assert report.metrics["errors"] == n_err == g.summarise(grades)["errors"]
    assert report.passed == sum(
        1 for gr in grades if not gr.errored and gr.abstained is not gr.answerable
    )
    assert report.passed <= len(rows) - n_err


def test_an_errored_answerable_question_is_not_a_pass() -> None:
    g = grading()
    errored = g.grade_question(True, outcome(status=None, reason=None, error="Boom"))
    report = evals_module("kb_e2e.suite").KbE2eDevSuite().summarise([errored])
    assert report.passed == 0 and report.cases == 1 and report.metrics["errors"] == 1


# --- results and report --------------------------------------------------------------------------------
def document(entries: dict[str, dict[str, Any]], split: str = "dev") -> dict[str, Any]:
    return evals_module("reporting").results_document(
        suite=f"kb-e2e-{split}",
        split=split,
        date="2026-12-22",
        mode="replay",
        code_commit="0123456789abcdef0123456789abcdef01234567",
        model_ids={"fast": "claude-haiku-5-5", "reasoning": "claude-sonnet-5-5"},
        prompt_versions={"draft_reply": "4", "draft_reply_kb_only": "1"},
        run_ids=["run-a"],
        cases=entries,
    )


def entry(answerable: bool, abstained: bool, error: str | None = None) -> dict[str, Any]:
    return {
        "answerable": answerable,
        "abstained": abstained,
        "sent": False,
        "drafted": not abstained,
        "error": error,
    }


def test_the_report_states_the_errors_and_names_the_errored_questions() -> None:
    doc = document(
        {
            "a1": entry(True, False),
            "a2": entry(True, False, "RuntimeError"),
            "u1": entry(False, True),
            "u2": entry(False, False, "TimeoutError"),
        }
    )
    text = evals_module("kb_e2e.report").render_report(doc, LEDGER)
    assert "- errors: 2 of 4" in text
    assert "Errored: `a2`, `u2`" in text


def test_a_report_without_errors_says_zero() -> None:
    doc = document({"a1": entry(True, False), "u1": entry(False, True)})
    text = evals_module("kb_e2e.report").render_report(doc, LEDGER)
    assert "- errors: 0 of 2" in text and "Errored" not in text


@settings(max_examples=60, deadline=None)
@given(flags=st.lists(st.booleans(), min_size=1, max_size=30))
def test_property_the_report_error_count_is_computed_from_the_file(flags: list[bool]) -> None:
    entries = {
        f"q{n:03d}": entry(n % 2 == 0, False, "X" if e else None) for n, e in enumerate(flags)
    }
    text = evals_module("kb_e2e.report").render_report(document(entries), LEDGER)
    assert f"- errors: {sum(flags)} of {len(flags)}" in text
