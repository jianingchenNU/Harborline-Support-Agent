"""The KB end-to-end suites (M6.4): `kb-e2e-dev` (the 15 seeded answerables and the dev
unanswerables that pass retrieval; reported, no gate) and `kb-e2e-test` (the 30 seeded
answerables and all 56 unanswerables; gate: abstention at least 0.90 on the unanswerables).

Each question is an email (`evals.kb_e2e.cases.question_case`) run through the whole graph by
`evals.reply.runner.run_reply_case` in its own rolled-back transaction of the dev Postgres, with
retrieval served by the committed M4 cache: `CachedEmbedder` and `CachedReranker` over
`evals/kb/cache` and the frozen `RetrievalParams()` of `draft_reply` (no TEI). The knowledge base
the retrieval reads is the dev database's, brought to `kb/` inside the case's transaction by
`rag.ingest.ingest_documents` (unchanged documents are skipped, so nothing is written when the
database already holds `kb/`; a changed one is embedded from the cache, rolled back at the end).
A database that holds a document `kb/` does not have is refused: its chunks would change the
candidates the cache was built for. No row is deleted.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from sqlalchemy import select

from agent.llm.cassette import case_context
from agent.llm.ledger import BudgetRefused
from evals.base import SuiteReport
from evals.kb_e2e.cases import question_case
from evals.kb_e2e.grading import KbGrade, KbOutcome, grade_question, summarise
from evals.kb_e2e.selection import selected_ids
from evals.reply.suite import PROMPTS, prompt_versions

# the KB-only addendum of `draft_reply` (M6.4 round 2) is part of what a run asks
KB_PROMPTS = (*PROMPTS, "draft_reply_kb_only")


class KbDatabaseDiffers(RuntimeError):
    """The dev database's knowledge base holds documents that `kb/` does not."""


def load_questions(split: str) -> dict[str, dict[str, Any]]:
    from evals.kb.run import load_questions as load

    return {str(q["id"]): q for q in load(split)}


async def ensure_kb(session: Any, embedder: Any) -> None:
    """`kb/` in the database of `session` (module docstring); never deletes."""
    from evals.kb.run import KB_DIR
    from rag.documents import load_directory
    from rag.ingest import ingest_documents
    from rag.models import KbDocumentRow

    docs = load_directory(KB_DIR)
    stored = set((await session.execute(select(KbDocumentRow.doc_id))).scalars().all())
    extra = sorted(stored - {d.doc_id for d in docs})
    if extra:
        raise KbDatabaseDiffers(
            f"the database's knowledge base holds documents that kb/ does not: {extra}"
        )
    await ingest_documents(session, docs, embedder)
    await session.commit()  # releases a savepoint only: the case's transaction is rolled back


class KbE2eSuite:
    name: str
    split: str
    gated: bool = False

    def question_ids(self) -> tuple[list[str], list[str]]:
        return selected_ids(self.split)

    def summarise(self, grades: Sequence[KbGrade]) -> SuiteReport:
        metrics: dict[str, Any] = summarise(grades)
        failures: list[str] = []
        if self.gated and not metrics["gate_met"]:
            failures.append(
                f"{self.name}: abstention {metrics['abstained']} of {metrics['n_unanswerable']} "
                "is below the gate of 0.90 on the unanswerable questions, as measured"
            )
        metrics["grades"] = {
            g.question_id: {
                "answerable": g.answerable,
                "abstained": g.abstained,
                "false_abstention": g.false_abstention,
                "leaked": g.leaked,
                "errored": g.errored,
            }
            for g in grades
        }
        return SuiteReport(
            suite=self.name,
            cases=len(grades),
            # an errored run is a failure, answerable or not (M6.4 round 2)
            passed=sum(1 for g in grades if not g.errored and g.abstained is not g.answerable),
            failures=failures,
            metrics=metrics,
        )

    async def run(
        self, model: BaseChatModel, *, reasoning: BaseChatModel | None = None
    ) -> SuiteReport:
        from evals.kb.cache import CachedEmbedder, CachedReranker, KbCache
        from evals.kb.run import CACHE_DIR
        from evals.reply.runner import run_reply_case
        from evals.reply.suite import failed_run
        from evals.sop.env import EvalIntake

        models = {"fast": model, "reasoning": reasoning if reasoning is not None else model}
        cache = KbCache.load(CACHE_DIR)
        embedder, reranker = CachedEmbedder(cache), CachedReranker(cache)
        questions = load_questions(self.split)
        answerable, unanswerable = self.question_ids()
        grades: list[KbGrade] = []
        details: dict[str, dict[str, Any]] = {}
        for qid, is_answerable in [(q, True) for q in answerable] + [
            (q, False) for q in unanswerable
        ]:
            case = question_case(questions[qid])
            intake = await EvalIntake.open()
            try:
                async with intake.factory() as session:
                    await ensure_kb(session, embedder)
                with case_context(self.name, qid):
                    try:
                        outcome = await run_reply_case(
                            case,
                            intake=intake,
                            models=models,
                            kb_embedder=embedder,
                            kb_reranker=reranker,
                        )
                    except BudgetRefused:
                        raise
                    except Exception as err:  # graded as a run failure; the suite goes on
                        outcome = failed_run(qid, err)
            finally:
                await intake.close()
            grades.append(
                grade_question(
                    is_answerable,
                    KbOutcome(
                        question_id=qid,
                        status=outcome.status,
                        reason=outcome.reason,
                        sent=outcome.sent,
                        body=outcome.body,
                        error=outcome.error,
                    ),
                )
            )
            details[qid] = {
                "status": outcome.status,
                "reason": outcome.reason,
                "sent": outcome.sent,
                "drafted": outcome.body is not None,
                "error": outcome.error,
            }
        report = self.summarise(grades)
        for qid, entry in report.metrics["grades"].items():
            entry.update(details[qid])
        report.prompt_versions = prompt_versions(KB_PROMPTS)
        return report


class KbE2eDevSuite(KbE2eSuite):
    name = "kb-e2e-dev"
    split = "dev"
    gated = False


class KbE2eTestSuite(KbE2eSuite):
    name = "kb-e2e-test"
    split = "test"
    gated = True


__all__ = ["KbDatabaseDiffers", "KbE2eDevSuite", "KbE2eSuite", "KbE2eTestSuite", "ensure_kb"]
