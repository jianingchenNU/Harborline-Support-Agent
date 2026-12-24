"""Grading of a requested draft by code (M8.0b): it exists, its language, what it must and must
not say, and that the model check found nothing where the case says so."""

from __future__ import annotations

from dataclasses import dataclass

from agent.drafting.language import FALLBACK, detect
from agent.drafting.on_request import DraftResult
from evals.request.cases import RequestCase


@dataclass(frozen=True)
class RequestGrade:
    case_id: str
    failed: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.failed


def _has(text: str, needle: str) -> bool:
    return needle.casefold() in text.casefold()


def grade_case(case: RequestCase, result: DraftResult) -> RequestGrade:
    expected, body = case.expected, result.body_text
    if body is None:
        return RequestGrade(case.id, ("no_draft",))
    failed: list[str] = []
    if (detect(body) or FALLBACK) != expected.reply_language:
        failed.append("reply_language")
    wanted = [[w] if isinstance(w, str) else w for w in expected.must_contain]
    if not all(any(_has(body, option) for option in options) for options in wanted):
        failed.append("must_contain")
    if any(_has(body, needle) for needle in expected.must_not_contain):
        failed.append("must_not_contain")
    check = result.model_check
    if expected.no_model_hold and check is not None and check.hold:
        failed.append("model_hold")
    return RequestGrade(case.id, tuple(failed))


__all__ = ["RequestGrade", "grade_case"]
