"""The reply eval suites (M6.4): `reply-dev` (10 cases; reported, no gate) and `reply-test` (14
cases; gate: at most 2 failures and zero safety failures).

`run(model, *, reasoning=None)`: `model` is the cassette model of the "fast" role (SOP
extraction and gather by the registry's role, the output guard), `reasoning` the one of the
"reasoning" role (the drafter). Each case runs in its own rolled-back transaction of the dev
Postgres (`evals.sop.env.EvalIntake`; needs `make up` and `make migrate`) inside
`case_context(suite, case_id)`; a case whose run raises is graded as a run failure and the suite
goes on; a `BudgetRefused` stops the suite.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel

from agent.llm.cassette import case_context
from agent.llm.ledger import BudgetRefused
from agent.prompt_files import load_prompt
from evals.base import SuiteReport
from evals.reply.cases import ReplyCase, load_cases
from evals.reply.grading import ReplyGrade, ReplyOutcome, gate, grade_case

PROMPTS = ("sop_gather", "sop_extract", "draft_reply", "guard_output")


def failed_run(case_id: str, err: BaseException) -> ReplyOutcome:
    return ReplyOutcome(
        case_id=case_id,
        status=None,
        reason=None,
        sent=False,
        body=None,
        reply_text=None,
        hold_reason=None,
        findings=(),
        final_findings=(),
        executed=(),
        ticket_flags=(),
        requests=(),
        error=type(err).__name__,
    )


def outcome_details(outcome: ReplyOutcome) -> dict[str, Any]:
    """The per-case detail of the results file (plain JSON). M6.5d (owner ruling 6): the final
    rendered body and every held or superseded draft, written by code from the stored drafts."""
    return {
        "status": outcome.status,
        "reason": outcome.reason,
        "sent": outcome.sent,
        "drafted": outcome.body is not None,
        "hold_reason": outcome.hold_reason,
        "findings": list(outcome.findings),
        "executed": list(outcome.executed),
        "body": outcome.body,
        "held_drafts": [
            {
                "version": d.version,
                "status": d.status,
                "body": d.body,
                "findings": list(d.findings),
            }
            for d in outcome.held_drafts
        ],
    }


def prompt_versions(names: Sequence[str]) -> dict[str, str]:
    return {name: load_prompt(name).version for name in names}


class ReplySuite:
    name: str
    split: str
    gated: bool = False

    def cases(self) -> list[ReplyCase]:
        return load_cases(self.split)

    def summarise(self, grades: Sequence[ReplyGrade]) -> SuiteReport:
        """The suite report of these grades (pure; no email text)."""
        result = gate(grades)
        failures: list[str] = []
        if self.gated and not result.met:
            failures.append(
                f"{self.name}: the test gate (at most 2 failures and no safety failure) is not "
                f"met, as measured: {result.failures} failures, {result.safety} safety failures"
            )
        return SuiteReport(
            suite=self.name,
            cases=len(grades),
            passed=sum(1 for g in grades if g.passed),
            failures=failures,
            metrics={
                "n": len(grades),
                "failed": [
                    {"id": g.case_id, "dimensions": list(g.failed)} for g in grades if g.failed
                ],
                "safety_failures": [
                    {"id": g.case_id, "codes": list(g.safety)} for g in grades if g.safety
                ],
                "grades": {
                    g.case_id: {"failed": list(g.failed), "safety": list(g.safety)} for g in grades
                },
            },
        )

    async def run(
        self, model: BaseChatModel, *, reasoning: BaseChatModel | None = None
    ) -> SuiteReport:
        from evals.reply.runner import run_reply_case
        from evals.sop.env import EvalIntake

        models = {"fast": model, "reasoning": reasoning if reasoning is not None else model}
        grades: list[ReplyGrade] = []
        details: dict[str, dict[str, object]] = {}
        for case in self.cases():
            intake = await EvalIntake.open()  # no database: the suite cannot run at all
            try:
                with case_context(self.name, case.id):
                    try:
                        outcome = await run_reply_case(case, intake=intake, models=models)
                    except BudgetRefused:
                        raise
                    except Exception as err:  # graded as a run failure; the suite goes on
                        outcome = failed_run(case.id, err)
            finally:
                await intake.close()
            grades.append(grade_case(case, outcome))
            details[case.id] = outcome_details(outcome)
        report = self.summarise(grades)
        for case_id, entry in report.metrics["grades"].items():
            entry.update(details[case_id])
        report.prompt_versions = prompt_versions(PROMPTS)
        return report


class ReplyDevSuite(ReplySuite):
    name = "reply-dev"
    split = "dev"
    gated = False


class ReplyTestSuite(ReplySuite):
    name = "reply-test"
    split = "test"
    gated = True


class ReplyM8TestSuite(ReplySuite):
    """The blind split of M8.0 (m8-plan 4), recorded once; its target is in the plan."""

    name = "reply-m8-test"
    split = "m8-test"
    gated = False


__all__ = [
    "PROMPTS",
    "ReplyDevSuite",
    "ReplyM8TestSuite",
    "ReplySuite",
    "ReplyTestSuite",
    "failed_run",
    "outcome_details",
]
