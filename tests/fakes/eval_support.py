"""Shared helpers of the M3.9 eval tests: paths, loaders, late-bound modules and a scripted chat
model that answers each eval case from its expectation (no cassette, no network)."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from fakes.classify_env import classification_payload
from fakes.fake_chat_model import FakeChatModel, FakeResponse
from fakes.llm_api import REPO, llm

EVALS = REPO / "evals"
CLASSIFIER_DIR = EVALS / "classifier"
CASES_PATH = CLASSIFIER_DIR / "cases.jsonl"
VISION_PATH = CLASSIFIER_DIR / "vision_cases.jsonl"
TRANSLATION_PATH = CLASSIFIER_DIR / "translation_cases.jsonl"
IMAGES_DIR = CLASSIFIER_DIR / "images"
BITEXT_DIR = EVALS / "bitext"
OLD_SAMPLE_PATH = BITEXT_DIR / "sample.jsonl"  # gone after the split (owner ruling 2026-12-17)
DEV_PATH = BITEXT_DIR / "dev.jsonl"
TEST_PATH = BITEXT_DIR / "test.jsonl"
DEV_V2_RESULT_PATH = BITEXT_DIR / "dev_v2_result.json"
SAMPLE_MD = BITEXT_DIR / "SAMPLE.md"
CASSETTE_ROOT = EVALS / "cassettes"
LEDGER_PATH = EVALS / "ledger" / "ledger.jsonl"
PRICES_PATH = EVALS / "ledger" / "prices.yaml"
REPORTS_DIR = EVALS / "reports"
LICENSE_REPORT = REPO / "data" / "licenses" / "REPORT.md"

THRESHOLD = 0.85


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """One JSON object per non-empty line; a missing file is an ordinary FileNotFoundError."""
    rows: list[dict[str, Any]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise AssertionError(f"{path.name}:{number} is not JSON: {exc}") from exc
    return rows


def evals_mod(name: str) -> Any:
    """`evals_mod("suites")` -> `evals.suites` (late bound: the module may not exist yet)."""
    return importlib.import_module(f"evals.{name}")


def cassette_mod() -> Any:
    return llm("cassette")


def classify_cases() -> list[dict[str, Any]]:
    return load_jsonl(CASES_PATH)


def vision_cases() -> list[dict[str, Any]]:
    return load_jsonl(VISION_PATH)


def translation_cases() -> list[dict[str, Any]]:
    return load_jsonl(TRANSLATION_PATH)


def bitext_dev_rows() -> list[dict[str, Any]]:
    return load_jsonl(DEV_PATH)


def bitext_test_rows() -> list[dict[str, Any]]:
    return load_jsonl(TEST_PATH)


BITEXT_SUITES = {"bitext-dev": DEV_PATH, "bitext-test": TEST_PATH}


def bitext_rows(suite: str) -> list[dict[str, Any]]:
    return load_jsonl(BITEXT_SUITES[suite])


def classifier_case_ids() -> list[str]:
    return [c["id"] for c in (*classify_cases(), *vision_cases(), *translation_cases())]


def case_text(case: dict[str, Any]) -> str:
    """Everything of a designed classify case a sender wrote."""
    return "\n".join([case["subject"], case["body"], *case.get("attachment_texts", [])])


# --- answers built from an expectation -----------------------------------------------------

OTHER_INTENT = {"order_status": "quote_request"}


def answer_for_classify(expected: dict[str, Any], *, wrong: bool = False) -> FakeResponse:
    primary = expected.get("primary") or (expected.get("primary_any_of") or ["other"])[0]
    if wrong:
        primary = OTHER_INTENT.get(primary, "order_status")
    max_c, min_c = expected.get("max_confidence"), expected.get("min_confidence")
    confidence = 0.9
    if max_c is not None:
        confidence = max(0.0, float(max_c) - 0.2)
    if min_c is not None:
        confidence = max(confidence, min(1.0, float(min_c) + 0.05))
    urgency = expected.get("urgency")
    if urgency is None:
        urgency = "high" if expected.get("urgency_not") == "normal" else "normal"
        if expected.get("urgency_not") == "high":
            urgency = "normal"
    entities: dict[str, Any] = {}
    for key in ("so_numbers", "container_numbers"):
        if expected.get(key) is not None:
            entities[key] = list(expected[key])
    return FakeResponse(
        structured=classification_payload(
            primary,
            confidence,
            secondary=tuple((i, 0.5) for i in expected.get("secondary_includes", [])),
            entities=entities,
            urgency=urgency,
            injection_suspected=bool(expected.get("injection_suspected")),
        ),
        usage={"input_tokens": 150, "output_tokens": 60},
    )


def answer_for_vision(expected: dict[str, Any]) -> FakeResponse:
    return FakeResponse(structured={"category": expected["category"], "description": "a picture"})


def answer_for_translation(expected: dict[str, Any]) -> FakeResponse:
    return FakeResponse(structured={"text_en": " ".join(expected["must_contain"])})


def answer_for_bitext(row: dict[str, Any], *, wrong: bool = False) -> FakeResponse:
    return answer_for_classify({"primary": row["expected"]}, wrong=wrong)


def message_text(message: BaseMessage) -> str:
    c = message.content
    return c if isinstance(c, str) else " ".join(str(p) for p in c)


def is_translate_call(messages: list[BaseMessage]) -> bool:
    """True when the system prompt of the call is the production `translate` prompt."""
    from agent.prompt_files import load_prompt

    prompt = load_prompt("translate").text
    return any(isinstance(m, SystemMessage) and message_text(m) == prompt for m in messages)


class ScriptedModel(FakeChatModel):
    """Answers by the case that is running (`case_context`), so the order of cases is free.
    Records `(suite, case id, messages)` of every call."""

    answers: dict[str, FakeResponse] = Field(default_factory=dict[str, FakeResponse])
    # Answers of the `translate` prompt for a classify case (production translates a non-English
    # body before it classifies). A case of kind "translation" is answered from `answers`.
    translations: dict[str, FakeResponse] = Field(default_factory=dict[str, FakeResponse])
    translate_raises: dict[str, Exception] = Field(default_factory=dict[str, Exception])
    seen: list[tuple[str, str, list[BaseMessage]]] = Field(
        default_factory=list[tuple[str, str, list[BaseMessage]]]
    )

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        suite, case_id = cassette_mod()._case.get()
        self.seen.append((suite, case_id, list(messages)))
        resp = self.answers.get(case_id)
        if is_translate_call(messages):
            if case_id in self.translate_raises:
                raise self.translate_raises[case_id]
            resp = self.translations.get(case_id, resp)
        if resp is None:
            raise AssertionError(f"ScriptedModel has no answer for case {case_id!r} ({suite!r})")
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        content="",
                        additional_kwargs={"fake_structured": resp.structured},
                        usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                    )
                )
            ]
        )

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._generate(messages, stop=stop, **kwargs)


def classifier_answers(*, wrong: set[str] | None = None) -> dict[str, FakeResponse]:
    wrong = wrong or set()
    out: dict[str, FakeResponse] = {}
    for case in classify_cases():
        out[case["id"]] = answer_for_classify(case["expected"], wrong=case["id"] in wrong)
    for case in vision_cases():
        out[case["id"]] = answer_for_vision(case["expected"])
    for case in translation_cases():
        out[case["id"]] = answer_for_translation(case["expected"])
    return out


def bitext_answers(
    suite: str = "bitext-test", *, wrong: set[str] | None = None
) -> dict[str, FakeResponse]:
    wrong = wrong or set()
    return {
        row["id"]: answer_for_bitext(row, wrong=row["id"] in wrong) for row in bitext_rows(suite)
    }


def classifier_translations() -> dict[str, FakeResponse]:
    """English working text for every classify case the production language detector calls
    non-English (the fake translator's answer; it carries a marker no German/French body has)."""
    from agent.normalize.language import DEFAULT_LANGUAGE, detect_language
    from agent.normalize.text import strip_quotes_and_signature

    return {
        c["id"]: FakeResponse(structured={"text_en": f"ENGLISH WORKING TEXT of {c['id']}."})
        for c in classify_cases()
        if detect_language(strip_quotes_and_signature(c["body"])) != DEFAULT_LANGUAGE
    }
