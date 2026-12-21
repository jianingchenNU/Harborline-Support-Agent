"""The M3.9 eval suites: `classifier` (30 designed classify cases + 3 vision + 3 translation),
`bitext-dev` (the Bitext dev sample: reported, no threshold) and `bitext-test` (the Bitext test
sample, threshold 0.85; owner ruling 2026-12-17). The suite name `bitext` is retired.

All call the production functions (`agent.classify.classify_text`, `validate_entities`,
`agent.normalize.enrich.describe_image`, `translate_to_english`), so the prompts, the single
`<untrusted_email>` block and the structured-output schemas are the ones the graph uses. The
classifier input is built like node `classify` builds it (subject line, text, attachment
texts); a suite never gives the model a sender, a buyer or any header but the subject (owner
item A). Every model call of a case runs inside `case_context(suite, case_id)`.

A classify case whose body is not English to the production detector is translated first, as
node `normalize` does it (stripped working text, body only), and the classifier and the entity
validators see the original subject with the English text (owner ruling 4, 2026-12-17). An
English case is sent with its body as written in the case file.

A case that raises (cassette miss, schema failure, model error) is a failure of that case and
the run goes on. Failure lines carry the case id, labels and numbers, never email text.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel

from agent.classification import Classification
from agent.classify import PROMPT_NAME, ClassificationSchemaError, classify_text, validate_entities
from agent.llm.cassette import CassetteMiss, case_context
from agent.nodes.normalize import MAX_WORKING_CHARS
from agent.normalize.enrich import describe_image, translate_to_english
from agent.normalize.language import DEFAULT_LANGUAGE, detect_language
from agent.normalize.text import strip_quotes_and_signature
from agent.prompt_files import load_prompt
from evals.base import SuiteReport
from evals.grading import (
    bitext_accuracy,
    grade_classification,
    grade_outcome,
    grade_translation,
    grade_vision,
)
from evals.kb.metrics import breakdown, gate_failures
from evals.kb.run import Factory, evaluate_split
from rag.embedding import Embedder
from rag.rerank import Reranker
from rag.retrieval import RetrievalParams

EVALS_DIR = Path(__file__).resolve().parent
CLASSIFIER_DIR = EVALS_DIR / "classifier"
CASES_PATH = CLASSIFIER_DIR / "cases.jsonl"
VISION_PATH = CLASSIFIER_DIR / "vision_cases.jsonl"
TRANSLATION_PATH = CLASSIFIER_DIR / "translation_cases.jsonl"
IMAGES_DIR = CLASSIFIER_DIR / "images"
BITEXT_DEV_PATH = EVALS_DIR / "bitext" / "dev.jsonl"
BITEXT_TEST_PATH = EVALS_DIR / "bitext" / "test.jsonl"

# features/02 "Robustness on Bitext variations", eval.md §2.2: applies to the TEST sample only.
BITEXT_THRESHOLD = 0.85
VISION_PROMPT, TRANSLATE_PROMPT = "vision_summary", "translate"


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def classifier_input(subject: str, body: str, attachment_texts: Sequence[str] = ()) -> str:
    """The text of the untrusted block, laid out as node `classify` laid it out before M6.2a.
    Since M6.2a the node sends attachment text in `<untrusted_attachment>` blocks of its own;
    this suite keeps the one-block layout its committed cassettes were recorded with (a test
    split is never re-recorded), so its attachment cases measure the pre-M6.2a layout."""
    parts: list[str] = []
    if subject.strip():
        parts.append(f"Subject: {subject.strip()}")
    if body:
        parts.append(body)
    parts += [
        f"Text of attachment attachment-{n}.txt:\n{text}"
        for n, text in enumerate(attachment_texts, start=1)
        if text
    ]
    return "\n\n".join(parts)


def describe_error(exc: BaseException) -> str:
    """Why a case could not be graded. Only messages known to carry no email text and no model
    answer are quoted; anything else is named by its type."""
    if isinstance(exc, CassetteMiss | ClassificationSchemaError | OutputParserException):
        return f"{type(exc).__name__}: {exc}"
    return type(exc).__name__


def _prompt_versions(*names: str) -> dict[str, str]:
    return {name: load_prompt(name).version for name in names}


async def _classify(model: BaseChatModel, text: str) -> Classification:
    """The classifier as the graph runs it: the model answer, then the deterministic entity
    validators against the text the sender wrote."""
    result = await classify_text(model, text)
    cleaned, _ = validate_entities(result, text=text)
    return cleaned


async def _english_body(model: BaseChatModel, body: str) -> str:
    """The body the classifier gets. Language decision and translation input are those of node
    `normalize`: the stripped working text, translated when it is neither empty nor English. A
    translation error propagates (the case fails; the classifier is not called). An English
    body is returned as written, so the request of an English case does not change."""
    working = strip_quotes_and_signature(body)[:MAX_WORKING_CHARS]
    if not working or detect_language(working) == DEFAULT_LANGUAGE:
        return body
    return (await translate_to_english(model, working)).replace("\x00", "")


def _image_path(name: str) -> Path:
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError("image path must stay inside evals/classifier/images")
    if rel.parts and rel.parts[0] == "images":
        return CLASSIFIER_DIR / rel
    return IMAGES_DIR / rel


class ClassifierSuite:
    """36 designed cases, one failure mode each; a case passes when every non-null expectation
    of its case file holds, and, where it has `expect_outcome`, when that outcome holds."""

    name = "classifier"

    async def _problems(self, model: BaseChatModel, case: Mapping[str, Any]) -> list[str]:
        kind = case["kind"]
        if kind == "classify":
            body = await _english_body(model, case["body"])
            text = classifier_input(case["subject"], body, case["attachment_texts"])
            got = await _classify(model, text)
            problems = grade_classification(case["expected"], got)
            outcome = case.get("expect_outcome")
            if outcome is not None:
                problems += grade_outcome(outcome, got)
            return problems
        if kind == "vision":
            data = _image_path(case["image"]).read_bytes()
            summary = await describe_image(model, data=data, mime=case["media_type"])
            return grade_vision(case["expected"], summary)
        if kind == "translation":
            return grade_translation(
                case["expected"], await translate_to_english(model, case["text"])
            )
        raise ValueError(f"unknown case kind {kind!r}")

    async def run(self, model: BaseChatModel) -> SuiteReport:
        cases = [
            *load_jsonl(CASES_PATH),
            *load_jsonl(VISION_PATH),
            *load_jsonl(TRANSLATION_PATH),
        ]
        passed = 0
        failures: list[str] = []
        for case in cases:
            case_id: str = case["id"]
            try:
                with case_context(self.name, case_id):
                    problems = await self._problems(model, case)
            except Exception as exc:  # one broken case must not stop the others
                failures.append(f"{case_id}: {describe_error(exc)}")
                continue
            if problems:
                failures.append(f"{case_id}: {'; '.join(problems)}")
            else:
                passed += 1
        return SuiteReport(
            suite=self.name,
            cases=len(cases),
            passed=passed,
            failures=failures,
            prompt_versions=_prompt_versions(PROMPT_NAME, VISION_PROMPT, TRANSLATE_PROMPT),
        )


class _BitextSuite:
    """Primary-intent accuracy on one committed Bitext sample. The utterance is the body of an
    email without a subject. `passed` counts the correct utterances; single wrong utterances
    are listed in `metrics["misclassified"]` (id, expected, got), not as failures. A case whose
    call raises is counted as wrong and the run goes on.

    With a `threshold` the suite fails (one failure line) when the overall accuracy is below
    it. Without one the accuracy is reported and never fails the suite; then the only failure
    is a case that could not be classified at all (a cassette miss is reported by the runner).
    """

    name: str
    path: Path
    threshold: float | None

    async def run(self, model: BaseChatModel) -> SuiteReport:
        rows = load_jsonl(self.path)
        pairs: list[tuple[str, str]] = []
        misclassified: list[dict[str, str]] = []
        errored: list[str] = []
        for row in rows:
            row_id: str = row["id"]
            expected: str = row["expected"]
            try:
                with case_context(self.name, row_id):
                    result = await _classify(model, classifier_input("", row["utterance"]))
                got = result.primary.intent.value
            except CassetteMiss:
                got = "(no cassette)"
            except Exception as exc:  # counted as wrong; the run goes on
                got = f"({type(exc).__name__})"
                errored.append(f"{row_id}: {describe_error(exc)}")
            pairs.append((expected, got))
            if got != expected:
                misclassified.append({"id": row_id, "expected": expected, "got": got})
        accuracy, per_intent = bitext_accuracy(pairs)
        failures: list[str] = []
        metrics: dict[str, Any] = {
            "accuracy": accuracy,
            "per_intent": dict(sorted(per_intent.items())),
            "misclassified": misclassified,
        }
        if self.threshold is None:
            failures += errored
        else:
            metrics["threshold"] = self.threshold
            if accuracy < self.threshold:
                failures.append(
                    f"accuracy {accuracy:.2f} is below the threshold {self.threshold:.2f} "
                    f"({len(rows) - len(misclassified)} of {len(rows)} utterances correct)"
                )
        return SuiteReport(
            suite=self.name,
            cases=len(rows),
            passed=len(rows) - len(misclassified),
            failures=failures,
            metrics=metrics,
            prompt_versions=_prompt_versions(PROMPT_NAME),
        )


class BitextDevSuite(_BitextSuite):
    """The dev sample (`bx-` ids): prompts may be revised against it, so it carries no
    threshold. Replayed and reported."""

    name = "bitext-dev"
    path = BITEXT_DEV_PATH
    threshold = None


class BitextTestSuite(_BitextSuite):
    """The test sample (`bt-` ids), disjoint from the dev sample: the 0.85 threshold and the
    feature 02 `@live` scenario apply to it."""

    name = "bitext-test"
    path = BITEXT_TEST_PATH
    threshold = BITEXT_THRESHOLD


class _KbSuite:
    """One split of the KB question set through `kb_search` (M4.4). It needs a database in
    which `kb/` is ingested, an embedder and a reranker (the cache wrappers in replay) and no
    chat model, so it is not in `evals.run.SUITES`; `python -m evals.kb.report` runs it. A
    cache miss or an `unavailable` result is raised: it fails the run, it is not a case."""

    name: str
    split: str
    gated: bool

    def __init__(
        self,
        *,
        session_factory: Factory,
        embedder: Embedder,
        reranker: Reranker,
        params: RetrievalParams,
        now: datetime,
    ) -> None:
        self._session_factory = session_factory
        self._embedder = embedder
        self._reranker = reranker
        self._params = params
        self._now = now

    async def run(self, model: BaseChatModel | None = None) -> SuiteReport:
        async with self._session_factory() as session:
            results = await evaluate_split(
                session,
                self.split,
                embedder=self._embedder,
                reranker=self._reranker,
                params=self._params,
                now=self._now,
            )
        table = breakdown(results)
        failed_gates = gate_failures(table["all"])
        wrong = len(table.missed) + len(table.answered)
        return SuiteReport(
            suite=self.name,
            cases=len(results),
            passed=len(results) - wrong,
            failures=list(failed_gates) if self.gated else [],
            metrics={"breakdown": table, "gate_failures": failed_gates},
        )


class KbDevSuite(_KbSuite):
    """The dev split: the parameters are tuned on it; reported, not gated."""

    name = "kb-dev"
    split = "dev"
    gated = False


class KbTestSuite(_KbSuite):
    """The held-out split (150 questions): the M4 gates of eval.md §2.3 (recall@6, MRR@6,
    abstention on out-of-domain questions) apply to its overall row."""

    name = "kb-test"
    split = "test"
    gated = True


__all__ = [
    "BITEXT_THRESHOLD",
    "BitextDevSuite",
    "BitextTestSuite",
    "ClassifierSuite",
    "KbDevSuite",
    "KbTestSuite",
    "classifier_input",
    "describe_error",
]
