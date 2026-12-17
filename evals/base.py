"""What a suite is and what it reports (shared by `evals.run` and `evals.suites`).

Kept apart from `evals.run` so that `python -m evals.run` (where the runner is `__main__`) and
the suites it registers use the same classes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from langchain_core.language_models import BaseChatModel


@dataclass
class SuiteReport:
    suite: str
    cases: int
    passed: int
    failures: list[str] = field(default_factory=list[str])
    misses: list[str] = field(default_factory=list[str])  # case ids without a cassette
    # Suite-specific numbers for the report (Bitext: `accuracy`, `threshold`, `per_intent`,
    # `misclassified`). Never email or utterance text.
    metrics: dict[str, Any] = field(default_factory=dict[str, Any])
    # Prompt name -> version header of the prompt files the suite's calls used.
    prompt_versions: dict[str, str] = field(default_factory=dict[str, str])


class Suite(Protocol):
    """One eval suite. `run` wraps each case's model calls in
    `agent.llm.cassette.case_context(self.name, case_id)`."""

    name: str

    async def run(self, model: BaseChatModel) -> SuiteReport: ...


__all__ = ["Suite", "SuiteReport"]
