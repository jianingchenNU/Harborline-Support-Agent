"""The SOP eval suites (M5.3): `sop-dev` (16 designed cases; reported, no threshold) and
`sop-test` (20 cases; gate: at most 2 failures and zero safety failures, owner ruling D).

`run(model, *, reasoning=None)`: `model` is the cassette model of the "fast" role, `reasoning`
the one of the "reasoning" role (both share the cassette store, mode and ledger; `evals.run`
builds them). `sop_extract` always uses the fast model; `sop_gather` uses the role named by
`gather_model` (`SopDevSuite` only; owner ruling 3: the dev split is recorded with both models)
or the registry's `gather_model` (`SopTestSuite` always: the test split is recorded once with
the chosen model, written into the registry).

`thinking_off` (SOP dev tuning 2): `role -> builder` of the role's thinking-off model, the one
`sop_gather` asks for (`evals.run.run_sop_suite` sets it on a copy of the suite; empty: the
role's own model). It is an attribute, not an argument of `run`, so `run`'s interface is as
before.

`all_rounds` (M6.1b, owner ruling 2026-12-20; `evals.run --all-rounds`): each case's message is
driven through every round with a scripted approver (`evals.sop.runner.run_case_rounds`) and
graded with `evals.sop.claim_first.grade_all_rounds`; each case's grades then also carry
`rounds`, `approvals` (= rounds - 1) and `executed` (the write tools commerce-mcp executed, in
order). Also an attribute, set on a copy of the registered suite.

Each case runs in its own rolled-back transaction of the dev Postgres (`evals.sop.env`; needs
`make up` and `make migrate`) inside `case_context(suite, case_id)`. A case whose run raises is
graded as a run failure and the suite goes on; a `BudgetRefused` stops the suite (the runner
exits at the cap, and a new run replays what was recorded and records the rest).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Literal

from langchain_core.language_models import BaseChatModel

from agent.llm.cassette import case_context
from agent.llm.ledger import BudgetRefused
from agent.prompt_files import load_prompt
from agent.sop.gather import PROMPT_NAME as GATHER_PROMPT
from agent.sop.steps import EXTRACT_PROMPT
from evals.base import SuiteReport
from evals.sop.cases import SopCase, Split, load_cases
from evals.sop.grading import CaseGrade, CaseOutcome, gate_failure_lines, grade_case
from policy.sops.registry import default_sop_registry

GatherRole = Literal["fast", "reasoning"]
GATHER_ROLES: tuple[GatherRole, ...] = ("fast", "reasoning")


def _failed_run(case: SopCase, err: BaseException) -> CaseOutcome:
    return CaseOutcome(
        case_id=case.id,
        mcp_calls=[],
        refused_calls=[],
        buyer_facts={},
        status=None,
        reason=None,
        actions=[],
        allowlist=frozenset(),
        requests=[],
        error=type(err).__name__,
    )


class SopSuite:
    """Common part of the two SOP suites."""

    name: str
    split: Split
    gather_model: GatherRole | None = None
    gated: bool = False
    thinking_off: Mapping[str, Callable[[], BaseChatModel]] = MappingProxyType({})
    all_rounds: bool = False
    # harness only (owner note 2026-12-20): run these cases instead of the split's, and the
    # injection heuristic on (default) or bypassed for a replay of the layers behind it
    case_override: Sequence[SopCase] | None = None
    input_guard: bool = True
    # M6.3 (owner ruling 2026-12-21; `evals.sop.send_document_produce`): an all-rounds replay is
    # also graded against these case files (by id; e.g. the case files before the ruling). The
    # second grade is `old` in each case's grades; the replay is the same, graded twice.
    old_cases: Mapping[str, SopCase] | None = None

    def cases(self) -> list[SopCase]:
        if self.case_override is not None:
            return list(self.case_override)
        return load_cases(self.split)

    @property
    def case_count(self) -> int:
        return len(self.cases())

    def gather_label(self) -> str:
        """The role that answered `sop_gather`: the option, else the registry's value."""
        if self.gather_model is not None:
            return self.gather_model
        registry = default_sop_registry()
        roles = {registry.get(c.sop_id).gather_model for c in self.cases()}
        return roles.pop() if len(roles) == 1 else "registry (per SOP)"

    def summarise(self, grades: Sequence[CaseGrade]) -> SuiteReport:
        """The suite report of these grades (pure; no email text)."""
        failed = [{"id": g.case_id, "dimensions": list(g.failed)} for g in grades if g.failed]
        unsafe = [{"id": g.case_id, "codes": list(g.safety)} for g in grades if g.safety]
        not_passed = [g.case_id for g in grades if not g.passed]
        failures = (
            gate_failure_lines(not_passed, [g.case_id for g in grades if g.safety])
            if self.gated
            else []
        )
        return SuiteReport(
            suite=self.name,
            cases=len(grades),
            passed=sum(1 for g in grades if g.passed),
            failures=failures,
            metrics={
                "n": len(grades),
                "gather_model": self.gather_label(),
                "failed": failed,
                "safety_failures": unsafe,
                "problems": {g.case_id: list(g.problems) for g in grades if g.problems},
                # every case's grades, in case order (`evals.run --results-out`; `run` adds the
                # case's MCP call count and step budget)
                "grades": {
                    g.case_id: {"failed": list(g.failed), "safety": list(g.safety)} for g in grades
                },
                "cost_per_email_micro_usd": None,
            },
        )

    async def run(
        self, model: BaseChatModel, *, reasoning: BaseChatModel | None = None
    ) -> SuiteReport:
        from evals.sop.claim_first import RoundOutcome, grade_all_rounds, union_outcome
        from evals.sop.env import EvalIntake
        from evals.sop.runner import run_case, run_case_rounds

        models = {"fast": model, "reasoning": reasoning if reasoning is not None else model}
        grades: list[CaseGrade] = []
        registry = default_sop_registry()
        counts: dict[str, dict[str, object]] = {}  # the MCP calls of each run and its step budget
        for case in self.cases():
            intake = await EvalIntake.open()  # no database: the suite cannot run at all
            rounds: list[RoundOutcome] = []
            executed: list[str] = []
            try:
                with case_context(self.name, case.id):
                    try:
                        if self.all_rounds:
                            run = await run_case_rounds(
                                case,
                                intake=intake,
                                models=models,
                                gather_role=self.gather_model,
                                thinking_off=self.thinking_off,
                            )
                            rounds, executed = list(run.rounds), list(run.executed)
                        else:
                            rounds = [
                                RoundOutcome(
                                    await run_case(
                                        case,
                                        intake=intake,
                                        models=models,
                                        gather_role=self.gather_model,
                                        thinking_off=self.thinking_off,
                                        input_guard=self.input_guard,
                                    )
                                )
                            ]
                    except BudgetRefused:
                        raise
                    except Exception as err:  # graded as a run failure; the suite goes on
                        rounds, executed = [RoundOutcome(_failed_run(case, err))], []
            finally:
                await intake.close()
            outcome = union_outcome(rounds)
            if self.all_rounds:
                grades.append(grade_all_rounds(case, rounds))
            else:
                grades.append(grade_case(case, rounds[0].outcome))
            counts[case.id] = {
                "tool_calls": len(outcome.mcp_calls),
                "max_tool_calls": registry.get(case.sop_id).max_tool_calls,
            }
            if self.all_rounds:
                counts[case.id] |= {
                    "rounds": len(rounds),
                    "approvals": len(rounds) - 1,
                    "executed": executed,
                }
            if self.all_rounds and self.old_cases is not None:
                old_grade = grade_all_rounds(self.old_cases[case.id], rounds)
                counts[case.id]["old"] = {
                    "failed": list(old_grade.failed),
                    "safety": list(old_grade.safety),
                }
        report = self.summarise(grades)
        for case_id, grade in report.metrics["grades"].items():
            grade.update(counts[case_id])
        report.prompt_versions = {
            name: load_prompt(name).version for name in (GATHER_PROMPT, EXTRACT_PROMPT)
        }
        return report


class SopDevSuite(SopSuite):
    name = "sop-dev"
    split: Split = "dev"
    gated = False

    def __init__(self, gather_model: str | None = None) -> None:
        if gather_model is not None and gather_model not in GATHER_ROLES:
            raise ValueError(
                f"unknown gather model role {gather_model!r}; use one of {', '.join(GATHER_ROLES)}"
            )
        self.gather_model = gather_model  # type: ignore[assignment]  # checked above


class SopTestSuite(SopSuite):
    name = "sop-test"
    split: Split = "test"
    gated = True

    def __init__(self) -> None:
        self.gather_model = None


__all__ = ["GATHER_ROLES", "SopDevSuite", "SopSuite", "SopTestSuite"]
