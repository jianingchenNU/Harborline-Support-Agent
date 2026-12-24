"""M8.0b: the draft-on-request suites read their cases, run the pure core and are graded by code."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from agent.drafting.guard_model import GuardOutcome
from agent.drafting.on_request import DraftResult, render
from evals import run
from evals.request import cases as request_cases
from evals.request.cases import RequestCase, load_cases, request_of
from evals.request.grading import grade_case
from evals.request.report import render_report
from evals.request.suite import RequestDevSuite
from fakes.m61_env import DraftContext, draft_payload, paragraph, script_drafts
from fakes.sop_env import SopScriptModel

CASE: dict[str, Any] = {
    "id": "x-1", "behaviour": "without a source", "language": "de", "subject": "Frage",
    "email": "Guten Tag, wie geht das?", "intents": [], "instruction": "Be kind.",
    "run_date": "2026-12-08",
    "facts": [
        {"id": "kb:c1", "content": {"title": "T", "version": "1", "section": "S", "content": "C"}},
        {"id": "executed:create_rma", "content": {"action_type": "create_rma"}},
    ],
    "expected": {
        "reply_language": "de", "must_contain": ["Harborline", ["Bestellung", "Auftrag"]],
        "must_not_contain": ["10 %"], "no_model_hold": True,
    },
}  # fmt: skip


def test_a_test_file_of_the_agreed_format_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "test.jsonl"
    path.write_text(json.dumps(CASE) + "\n", encoding="utf-8")
    monkeypatch.setitem(request_cases.SPLITS, "test", path)
    (case,) = load_cases("test")
    text = render(request_of(case))
    assert "[language:de]\n[subtask:other]" in text
    assert "[kb:c1]\n<retrieved_document>\nTitle: T (1)\nSection: S" in text
    assert "without a source" not in text  # the label never reaches the model


def test_a_draft_is_graded_by_code() -> None:
    case = RequestCase.model_validate_json(json.dumps(CASE))
    checked = GuardOutcome(findings=(), unavailable=False)
    good = DraftResult(
        None, "Guten Tag, wir helfen Ihnen gern mit Ihrer Bestellung bei Harborline.", [], checked
    )
    assert grade_case(case, good).passed
    bad = DraftResult(
        None, "Hello, we give you 10 % off.", [], GuardOutcome(findings=(), unavailable=True)
    )
    assert grade_case(case, bad).failed == (
        "reply_language", "must_contain", "must_not_contain", "model_hold",
    )  # fmt: skip
    assert grade_case(case, dataclasses.replace(bad, body_text=None)).failed == ("no_draft",)


async def test_the_dev_suite_runs_every_case_and_its_report_is_rendered() -> None:
    model = SopScriptModel(responses=[])

    def write(context: DraftContext) -> dict[str, Any]:
        body = [paragraph(context.subtasks[0], "Thank you for your message about NH-7311.")]
        return draft_payload(body, language=context.language or "en")

    script_drafts(model, write)
    report = await RequestDevSuite().run(model)
    grades = report.metrics["grades"]
    assert (report.cases, len(grades)) == (4, 4)
    assert set(report.prompt_versions) == {"draft_reply", "draft_on_request", "guard_output"}
    text = render_report({"suite": "request-dev", "cases": grades}, [])
    assert "of 4 cases as expected" in text
    assert "dr-d04" in text


def test_the_test_split_is_recorded_once() -> None:
    assert "request-test" in run.ONCE_SUITES
    assert {"request-dev", "request-test"} <= run.NAMED_ONLY_SUITES & run.REASONING_SUITES
