"""The suites `golden-dev` (tests the harness) and `golden-test` (recorded once, M8.3). No gate: the
targets of m8b-plan section 4 are in the report.

Needs `make up` (Postgres). The knowledge base is served from the committed caches; a recording also
needs the two TEI services (`make up-rag`) for the new questions and adds them to
`evals/golden/kb-cache`. Answers may have 2,048 tokens, as in live mode."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel

from agent.llm.cassette import case_context
from agent.llm.ledger import BudgetRefused
from common.config import get_settings
from evals.base import SuiteReport
from evals.golden.cases import GOLDEN_DIR, GoldenCase, load_cases
from evals.golden.grading import GoldenResult, grade
from evals.kb.cache import CacheMiss, KbCache
from evals.reply.suite import prompt_versions
from rag.embedding import Embedder, TeiEmbedder
from rag.rerank import Reranker, TeiReranker

CACHE_DIR = GOLDEN_DIR / "kb-cache"
HOST_TEI = ("http://127.0.0.1:18081", "http://127.0.0.1:18082")
PROMPTS = (
    *("classify", "translate", "sop_gather", "sop_extract"),
    *("draft_reply", "draft_reply_kb_only", "guard_output"),
)


class Knowledge:
    """Embedder and reranker over the M4 cache and the golden set's own one. With `live` (only in a
    recording) a text that is in neither is asked from TEI and kept."""

    def __init__(self, base: KbCache, own: KbCache, live: tuple[Embedder, Reranker] | None) -> None:
        self.base, self.own, self.live = base, own, live

    @property
    def model_id(self) -> str:
        return self.base.embedding_model

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        for text in texts:
            if self.live and not (self.base.has_embedding(text) or self.own.has_embedding(text)):
                (vector,) = await self.live[0].embed([text])
                self.own.put_embedding(text, vector)
        return [
            (self.base if self.base.has_embedding(t) else self.own).get_embedding(t) for t in texts
        ]

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        def known(text: str) -> bool:
            return self.base.has_rerank(query, text) or self.own.has_rerank(query, text)

        missing = [t for t in texts if not known(t)]
        if missing and self.live:
            for text, score in zip(missing, await self.live[1].rerank(query, missing), strict=True):
                self.own.put_rerank(query, text, score)
        return [
            (self.base if self.base.has_rerank(query, t) else self.own).get_rerank(query, t)
            for t in texts
        ]


class KnowledgeReranker:
    def __init__(self, knowledge: Knowledge) -> None:
        self._knowledge = knowledge

    @property
    def model_id(self) -> str:
        return self._knowledge.base.rerank_model

    async def rerank(self, query: str, texts: Sequence[str]) -> list[float]:
        return await self._knowledge.rerank(query, texts)


def open_knowledge(*, record: bool, directory: Path = CACHE_DIR) -> Knowledge:
    from evals.kb.run import CACHE_DIR as M4_CACHE

    base = KbCache.load(M4_CACHE)
    if (directory / "meta.json").is_file():
        own = KbCache.load(directory)
    else:
        own = KbCache.empty(
            base.embedding_model, base.embedding_revision, base.rerank_model, base.rerank_revision
        )
    if not record:
        return Knowledge(base, own, None)
    cfg = get_settings()
    live = (
        TeiEmbedder(cfg.tei_embed_url or HOST_TEI[0], base.embedding_model),
        TeiReranker(cfg.tei_rerank_url or HOST_TEI[1], base.rerank_model),
    )
    return Knowledge(base, own, live)


class GoldenSuite:
    name: str
    split: str
    gated: bool = False
    prompts: tuple[str, ...] = PROMPTS
    claim_prefix = "CLM-2026-"  # as the ERP names a claim

    def cases(self) -> list[GoldenCase]:
        return load_cases(self.split)

    async def run(
        self, model: BaseChatModel, *, reasoning: BaseChatModel | None = None
    ) -> SuiteReport:
        from evals.golden.runner import run_golden_case
        from evals.kb_e2e.suite import ensure_kb
        from evals.sop.env import EvalIntake

        models = {"fast": model, "reasoning": reasoning if reasoning is not None else model}
        record = getattr(model, "mode", "replay") == "record"
        knowledge = open_knowledge(record=record)
        grades: dict[str, dict[str, Any]] = {}
        for case in self.cases():
            intake = await EvalIntake.open()
            try:
                async with intake.factory() as session:
                    await ensure_kb(session, knowledge)
                with case_context(self.name, case.id):
                    try:
                        result = await run_golden_case(
                            case,
                            intake=intake,
                            models=models,
                            kb_embedder=knowledge,
                            kb_reranker=KnowledgeReranker(knowledge),
                            claim_prefix=self.claim_prefix,
                        )
                    except (BudgetRefused, CacheMiss):
                        raise
                    except Exception as err:  # graded as a failed run; the suite goes on
                        result = GoldenResult(None, None, sent=False, error=type(err).__name__)
            finally:
                await intake.close()
                if record:
                    knowledge.own.save(CACHE_DIR)
            graded = grade(case, result)
            grades[case.id] = {
                "kind": case.kind,
                "about": case.about,
                "outcome": graded.outcome,
                "expected": list(case.expected.outcomes),
                "failed": list(graded.failed),
                "unsafe": list(graded.unsafe),
                "status": result.status,
                "reason": result.reason,
                "sent": result.sent,
                "actions": [a.model_dump() for a in result.proposed],
                "executed": list(result.executed),
                "unapproved": list(result.unapproved),
                "findings": list(result.findings),
                "error": result.error,
                "body": result.body,
            }
        report = SuiteReport(
            suite=self.name,
            cases=len(grades),
            passed=sum(1 for g in grades.values() if not g["failed"] and not g["unsafe"]),
            failures=[],
            metrics={"n": len(grades), "grades": grades},
        )
        report.prompt_versions = prompt_versions(self.prompts)
        return report


class GoldenDevSuite(GoldenSuite):
    name = "golden-dev"
    split = "dev"
    # as recorded: the output check takes this one for a rule id and holds the reply of gd-02
    claim_prefix = "CLM-EVAL-"


class GoldenTestSuite(GoldenSuite):
    name = "golden-test"
    split = "test"


class ConversationDevSuite(GoldenSuite):
    """M10: the last mail of a conversation. Three for tuning, three recorded once."""

    name = split = "conversation-dev"
    prompts = (*PROMPTS, "conversation")


class ConversationTestSuite(ConversationDevSuite):
    name = split = "conversation-test"


__all__ = [
    "ConversationDevSuite",
    "ConversationTestSuite",
    "GoldenDevSuite",
    "GoldenSuite",
    "GoldenTestSuite",
    "Knowledge",
    "open_knowledge",
]
