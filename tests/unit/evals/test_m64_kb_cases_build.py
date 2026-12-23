# ruff: noqa: PT018
"""M6.4: every KB end-to-end question builds a valid reply case, offline.

Found when recording kb-e2e-dev: `evals.kb_e2e.cases.question_case` built a `ReplyCase` without
the fields added in 5b133db (`expectation_note`, `expected.flags`) and raised a ValidationError on
q095 before any model call. The case-building path of both suites (the selection, the question
files, `question_case`) is exercised here with no model and no database, up to the case list.
"""

from __future__ import annotations

from typing import Any

import pytest

from fakes.m64_env import evals_module, selection

COUNTS = {"dev": (15, 9), "test": (30, 56)}  # the committed selection: 24 dev, 86 test
SUITES = [("kb-e2e-dev", "KbE2eDevSuite", "dev"), ("kb-e2e-test", "KbE2eTestSuite", "test")]


def kb_cases() -> Any:
    return evals_module("kb_e2e.cases")


def kb_suite() -> Any:
    return evals_module("kb_e2e.suite")


def test_the_selection_file_and_the_suites_name_the_same_questions() -> None:
    sel = selection()
    for name, cls, split in SUITES:
        suite = getattr(kb_suite(), cls)()
        assert suite.name == name and suite.split == split
        answerable, unanswerable = suite.question_ids()
        key = "unanswerable" if split == "test" else "unanswerable_passing_retrieval"
        assert answerable == sel[split]["answerable"]
        assert unanswerable == sel[split][key]
        assert answerable and unanswerable


@pytest.mark.parametrize(("name", "cls", "split"), SUITES)
def test_every_selected_question_builds_a_valid_reply_case(name: str, cls: str, split: str) -> None:
    suite = getattr(kb_suite(), cls)()
    answerable, unanswerable = suite.question_ids()
    questions = kb_suite().load_questions(split)
    reply_case = evals_module("reply.cases").ReplyCase
    built = 0
    for qid in [*answerable, *unanswerable]:
        assert qid in questions, f"{name}: {qid} is not in the {split} question file"
        case = kb_cases().question_case(questions[qid])
        assert isinstance(case, reply_case)
        assert case.id == qid
        assert case.expected.flags == [] or tuple(case.expected.flags) == (), qid
        assert case.expectation_note is None, qid
        assert case.intent == kb_cases().KB_INTENT and case.sop_id == kb_cases().KB_SOP
        assert case.erp.orders == [] and case.erp.shipment is None
        assert case.sender == "verified" and case.thread == []
        built += 1
    assert (len(answerable), len(unanswerable)) == COUNTS[split]
    assert built == sum(COUNTS[split])


@pytest.mark.parametrize("split", ["dev", "test"])
def test_a_question_builds_whatever_its_language_field_holds(split: str) -> None:
    questions = kb_suite().load_questions(split)
    langs = {str(q.get("lang")) for q in questions.values()}
    assert langs, "the question file names no language"
    for lang in langs | {"None"}:
        q = {
            "id": "q-x",
            "question": "How long is the warranty?",
            "lang": None if lang == "None" else lang,
        }
        case = kb_cases().question_case(q)
        assert case.email == "How long is the warranty?" and case.subject == ""


def test_the_case_builder_needs_no_model_and_no_database() -> None:
    import inspect

    source = inspect.getsource(kb_cases())
    for forbidden in ("EvalIntake", "run_reply_case", "ChatModel", "session", "get_settings"):
        assert forbidden not in source, forbidden
