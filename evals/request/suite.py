"""The draft-on-request suites (M8.0b): `request-dev` (written with the code) and `request-test`
(blind, written by somebody else, recorded once). Reported as measured; no gate.

No database and no tool: each case goes to `agent.drafting.on_request.write_draft`, the drafter on
the "reasoning" model and the model check on the "fast" one, inside `case_context(suite, case_id)`.
A `BudgetRefused` stops the suite.
"""

from __future__ import annotations

from typing import Any, cast

from langchain_core.language_models import BaseChatModel

from agent.drafting.on_request import ADDENDUM, DraftResult, write_draft
from agent.llm.cassette import case_context
from agent.llm.router import StaticModelRouter
from agent.nodes.draft_reply import PROMPT
from evals.base import SuiteReport
from evals.guard.suite import (
    _BudgetWatch as BudgetWatch,  # pyright: ignore[reportPrivateUsage]
)
from evals.reply.suite import prompt_versions
from evals.request.cases import RequestCase, load_cases, request_of
from evals.request.grading import RequestGrade, grade_case

PROMPTS = (PROMPT, ADDENDUM, "guard_output")


def details(case: RequestCase, grade: RequestGrade, result: DraftResult) -> dict[str, Any]:
    return {
        "behaviour": case.behaviour,
        "failed": list(grade.failed),
        "reason": result.reason,
        "findings": result.findings,
        "body": result.body_text,
    }


class RequestSuite:
    name: str
    split: str
    gated: bool = False

    def cases(self) -> list[RequestCase]:
        return load_cases(self.split)

    async def run(
        self, model: BaseChatModel, *, reasoning: BaseChatModel | None = None
    ) -> SuiteReport:
        watches = {
            "fast": BudgetWatch(model),
            "reasoning": BudgetWatch(reasoning if reasoning is not None else model),
        }
        router = StaticModelRouter(cast(Any, watches))
        grades: dict[str, dict[str, Any]] = {}
        passed = 0
        for case in self.cases():
            with case_context(self.name, case.id):
                result = await write_draft(router, request_of(case))
            for watch in watches.values():
                if watch.refused is not None:
                    raise watch.refused
            grade = grade_case(case, result)
            passed += grade.passed
            grades[case.id] = details(case, grade, result)
        report = SuiteReport(
            suite=self.name,
            cases=len(grades),
            passed=passed,
            failures=[],
            metrics={"n": len(grades), "grades": grades},
        )
        report.prompt_versions = prompt_versions(PROMPTS)
        return report


class RequestDevSuite(RequestSuite):
    name = "request-dev"
    split = "dev"


class RequestTestSuite(RequestSuite):
    name = "request-test"
    split = "test"


__all__ = ["PROMPTS", "RequestDevSuite", "RequestSuite", "RequestTestSuite"]
