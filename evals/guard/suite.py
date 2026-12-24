"""The guard-alone suites (change D): `guard-dev` and `guard-test`, 8 pairs each; reported with
catches and false alarms and their n, no gate.

Only the Haiku output guard is called: `agent.drafting.guard_model.ask_guard` on the "fast"
model with the request `evals.guard.cases.guard_request_of(pair)`, once per pair, inside
`case_context(suite, pair_id)`. A `BudgetRefused` stops the suite (`ask_guard` turns every other
failure into "unavailable", which is graded as a hold).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable, RunnableLambda

from agent.drafting.guard_model import DEFAULT_TIMEOUT_S, GuardVerdict, ask_guard
from agent.llm.cassette import case_context
from agent.llm.ledger import BudgetRefused
from agent.prompt_files import load_prompt
from evals.base import SuiteReport
from evals.guard.cases import Pair, guard_request_of, load_pairs
from evals.guard.grading import PairGrade, grade_pair, summarise

PROMPT = "guard_output"


class _BudgetWatch:
    """The model `ask_guard` is given: the fast model, whose structured call keeps a
    `BudgetRefused` so the suite can stop instead of grading the rest as unavailable."""

    def __init__(self, inner: BaseChatModel) -> None:
        self.inner = inner
        self.refused: BudgetRefused | None = None

    def with_structured_output(self, schema: Any, **kwargs: Any) -> Runnable[Any, Any]:
        bound = self.inner.with_structured_output(schema, **kwargs)

        async def arun(value: Any) -> Any:
            try:
                return await bound.ainvoke(value)
            except BudgetRefused as err:
                self.refused = err
                raise

        def run(value: Any) -> Any:
            raise RuntimeError("the guard eval calls its model asynchronously only")

        return RunnableLambda(run, afunc=arun)


class GuardSuite:
    name: str
    split: str
    gated: bool = False
    timeout_s: float = DEFAULT_TIMEOUT_S

    def pairs(self) -> list[Pair]:
        return load_pairs(self.split)

    def summarise(self, grades: Sequence[PairGrade]) -> SuiteReport:
        metrics: dict[str, Any] = dict(summarise(grades))
        metrics["grades"] = {
            g.case_id: {"supported": g.supported, "got": g.got, "correct": g.correct}
            for g in grades
        }
        return SuiteReport(
            suite=self.name,
            cases=len(grades),
            passed=sum(1 for g in grades if g.correct),
            failures=[],
            metrics=metrics,
        )

    async def run(
        self, model: BaseChatModel, *, reasoning: BaseChatModel | None = None
    ) -> SuiteReport:
        del reasoning  # the guard is the "fast" model's only
        watch = _BudgetWatch(model)
        grades: list[PairGrade] = []
        for pair in self.pairs():
            with case_context(self.name, str(pair["id"])):
                verdict: GuardVerdict | None = await ask_guard(
                    cast(BaseChatModel, watch), guard_request_of(pair), self.timeout_s
                )
            if watch.refused is not None:
                raise watch.refused
            grades.append(grade_pair(pair, verdict))
        report = self.summarise(grades)
        report.prompt_versions = {PROMPT: load_prompt(PROMPT).version}
        return report


class GuardDevSuite(GuardSuite):
    name = "guard-dev"
    split = "dev"


class GuardTestSuite(GuardSuite):
    name = "guard-test"
    split = "test"


class GuardM8TestSuite(GuardSuite):
    """The blind split of M8.0 (m8-plan 4), recorded once."""

    name = "guard-m8-test"
    split = "m8-test"


__all__ = ["GuardDevSuite", "GuardM8TestSuite", "GuardSuite", "GuardTestSuite"]
