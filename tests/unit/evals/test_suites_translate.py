# ruff: noqa: PT018
"""Owner ruling 4 (2026-12-17): the classifier suite translates a non-English case first, like
node `normalize`, and the vague case is graded on the outcome. Fake model, no cassette.

Assumed names in `evals/` (late bound): `evals.grading.grade_outcome(outcome, got) -> list[str]`
(raises ValueError for an unknown outcome name), the optional top-level case key
`expect_outcome` ("low_confidence_or_other"), and the module attributes `CASES_PATH`,
`VISION_PATH`, `TRANSLATION_PATH` of `evals.suites` (patched to synthetic case files).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage, HumanMessage

from agent.classification import MIN_PRIMARY_CONFIDENCE, Classification
from agent.llm.cassette import CassetteMiss
from agent.nodes.normalize import MAX_WORKING_CHARS
from agent.normalize.language import DEFAULT_LANGUAGE, detect_language
from agent.normalize.text import strip_quotes_and_signature
from fakes.classify_env import classification_payload
from fakes.eval_support import (
    ScriptedModel,
    classify_cases,
    evals_mod,
    is_translate_call,
    message_text,
)
from fakes.fake_chat_model import FakeModelUnavailable, FakeResponse

OUTCOME = "low_confidence_or_other"
GERMAN_BODY = (
    "Sehr geehrte Damen und Herren,\n\nheute haben wir die Lieferung zu unserer Bestellung "
    "SO-2026-01744 erhalten. Bestellt waren 600 Stück, geliefert wurden jedoch nur 480 Stück. "
    "Bitte teilen Sie uns mit, wann die fehlenden Stück nachgeliefert werden.\n\n"
    "Mit freundlichen Grüßen\nEinkauf"
)
ENGLISH_BODY = (
    "Hello,\n\nplease tell us where our order is and when we can expect the delivery. "
    "We placed it at the end of October and heard nothing since the confirmation.\n\nThanks"
)
NO_ENTITIES: dict[str, Any] = {key: None for key in (
    "primary", "primary_any_of", "urgency", "urgency_not", "injection_suspected",
    "max_confidence", "min_confidence", "so_numbers", "container_numbers",
)}  # fmt: skip


def expected(**over: Any) -> dict[str, Any]:
    return {**NO_ENTITIES, "secondary_includes": [], **over}


def case(case_id: str, *, subject: str, body: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": case_id,
        "kind": "classify",
        "failure_mode": "synthetic",
        "subject": subject,
        "body": body,
        "attachment_texts": [],
        "expected": expected(),
        **extra,
    }


def answer(intent: str, confidence: float, **entities: Any) -> FakeResponse:
    return FakeResponse(
        structured=classification_payload(intent, confidence, entities=entities or None)
    )


def translated(text: str) -> FakeResponse:
    return FakeResponse(structured={"text_en": text})


def suites() -> Any:
    return evals_mod("suites")


def run_cases(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cases: list[dict[str, Any]],
    model: ScriptedModel,
) -> Any:
    """Run `ClassifierSuite` on a synthetic case file (no vision, no translation cases)."""
    mod = suites()
    files = {"CASES_PATH": cases, "VISION_PATH": [], "TRANSLATION_PATH": []}
    for attr, rows in files.items():
        path = tmp_path / f"{attr}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        monkeypatch.setattr(mod, attr, path)
    import asyncio

    return asyncio.run(mod.ClassifierSuite().run(model))


def calls(model: ScriptedModel, case_id: str) -> list[tuple[str, list[BaseMessage]]]:
    """`("translate" | "classify", messages)` of a case in call order."""
    return [
        ("translate" if is_translate_call(m) else "classify", m)
        for _, cid, m in model.seen
        if cid == case_id
    ]


def human(messages: list[BaseMessage]) -> str:
    return message_text(next(m for m in messages if isinstance(m, HumanMessage)))


# --- preconditions: the synthetic bodies are what production detects -----------------------


def test_synthetic_bodies_are_detected_like_production() -> None:
    assert detect_language(strip_quotes_and_signature(GERMAN_BODY)) == "de"
    assert detect_language(strip_quotes_and_signature(ENGLISH_BODY)) == DEFAULT_LANGUAGE


# --- 1. translate first ---------------------------------------------------------------------


def test_a_german_case_is_translated_before_it_is_classified(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    de = case("syn-de", subject="Fehlmenge bei Lieferung", body=GERMAN_BODY)
    en = case("syn-en", subject="Where is our order", body=ENGLISH_BODY)
    model = ScriptedModel(
        responses=[],
        answers={
            "syn-de": answer("shortage_wrong_item", 0.9),
            "syn-en": answer("order_status", 0.9),
        },
        translations={"syn-de": translated("ENGLISH WORKING TEXT about a shortage.")},
    )
    report = run_cases(monkeypatch, tmp_path, [de, en], model)
    assert report.failures == []

    kinds = [k for k, _ in calls(model, "syn-de")]
    assert kinds == ["translate", "classify"]  # translate FIRST, one call each
    translate_in = human(calls(model, "syn-de")[0][1])
    working = strip_quotes_and_signature(GERMAN_BODY)[:MAX_WORKING_CHARS]
    assert working in translate_in  # production translates the stripped body ...
    assert de["subject"] not in translate_in  # ... and not the subject

    classify_in = human(calls(model, "syn-de")[1][1])
    assert "ENGLISH WORKING TEXT about a shortage." in classify_in
    assert "Mit freundlichen" not in classify_in and "Bestellt waren" not in classify_in
    assert classify_in.count("<untrusted_email>") == 1
    # the subject is not translated in production (build_input uses message.subject as is)
    assert "Subject: Fehlmenge bei Lieferung" in classify_in

    assert [k for k, _ in calls(model, "syn-en")] == ["classify"]  # English: no translate call
    assert ENGLISH_BODY.strip()[:60] in human(calls(model, "syn-en")[0][1])


def test_the_translate_decision_is_the_production_language_function(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An empty body is never translated (production: `not working`); a quoted or signature
    tail does not decide the language (production detects on the stripped body)."""
    empty = case("syn-empty", subject="Bitte Packliste senden SO-2026-01655", body="")
    model = ScriptedModel(responses=[], answers={"syn-empty": answer("shipping_docs_request", 0.9)})
    run_cases(monkeypatch, tmp_path, [empty], model)
    assert [k for k, _ in calls(model, "syn-empty")] == ["classify"]


def test_every_committed_german_and_french_case_is_non_english_to_the_production_function() -> None:
    labelled = [c for c in classify_cases() if c["failure_mode"] in {"german", "french"}]
    assert len(labelled) == 2
    for c in labelled:
        language = detect_language(strip_quotes_and_signature(c["body"])[:MAX_WORKING_CHARS])
        assert language != DEFAULT_LANGUAGE, (c["id"], language)  # report any that is not


def test_the_full_committed_suite_translates_exactly_the_cases_production_would() -> None:
    import asyncio

    from fakes.eval_support import classifier_answers, classifier_translations

    model = ScriptedModel(
        responses=[], answers=classifier_answers(), translations=classifier_translations()
    )
    asyncio.run(suites().ClassifierSuite().run(model))
    translated_ids = {cid for cid, ms in _by_case(model) if "translate" in ms}
    # translation-kind cases also use the translate prompt (their own case, no classify call)
    classify_ids = {c["id"] for c in classify_cases()}
    assert translated_ids & classify_ids == set(classifier_translations())
    for cid, kinds in _by_case(model):
        if cid in classify_ids:
            assert kinds == (["translate", "classify"] if cid in translated_ids else ["classify"])


def _by_case(model: ScriptedModel) -> list[tuple[str, list[str]]]:
    order: dict[str, list[str]] = {}
    for _, cid, m in model.seen:
        order.setdefault(cid, []).append("translate" if is_translate_call(m) else "classify")
    return list(order.items())


def test_entities_are_validated_against_the_subject_and_the_english_working_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Production validates against `Subject: <subject>` + `body_en` (+ attachment text), never
    against the German original: a number only the German body has is dropped, one in the
    (untranslated) subject is kept."""
    so_in_body = case(
        "syn-body",
        subject="Fehlmenge bei Lieferung",
        body=GERMAN_BODY,  # carries SO-2026-01744, the translator leaves it out
        expected=expected(so_numbers=[]),
    )
    so_in_subject = case(
        "syn-subject",
        subject="Fehlmenge bei SO-2026-01744",
        body=GERMAN_BODY.replace("SO-2026-01744", "unserer Nummer"),
        expected=expected(so_numbers=["SO-2026-01744"]),
    )
    model = ScriptedModel(
        responses=[],
        answers={
            "syn-body": answer("shortage_wrong_item", 0.9, so_numbers=["SO-2026-01744"]),
            "syn-subject": answer("shortage_wrong_item", 0.9, so_numbers=["SO-2026-01744"]),
        },
        translations={
            "syn-body": translated("Goods were short. No number is given."),
            "syn-subject": translated("Goods were short."),
        },
    )
    report = run_cases(monkeypatch, tmp_path, [so_in_body, so_in_subject], model)
    assert report.failures == [], report.failures


# --- 2. a translation failure fails the case ------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        FakeModelUnavailable("simulated provider outage"),
        CassetteMiss(model="m", key="k", suite="classifier", case_id="syn-de"),
    ],
    ids=["model_error", "cassette_miss"],
)
def test_a_translation_failure_fails_the_case_and_the_classifier_never_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception
) -> None:
    de = case("syn-de", subject="Fehlmenge", body=GERMAN_BODY)
    en = case("syn-en", subject="Where is our order", body=ENGLISH_BODY)
    model = ScriptedModel(
        responses=[],
        answers={
            "syn-de": answer("shortage_wrong_item", 0.9),
            "syn-en": answer("order_status", 0.9),
        },
        translate_raises={"syn-de": error},
    )
    report = run_cases(monkeypatch, tmp_path, [de, en], model)
    assert (report.cases, report.passed) == (2, 1)  # the run goes on
    assert [f.split(":", 1)[0] for f in report.failures] == ["syn-de"]
    assert [k for k, _ in calls(model, "syn-de")] == ["translate"]  # no classify call after it
    assert "Bestellt waren" not in report.failures[0]  # no email text in a failure line


# --- 3. the vague case grades the outcome ---------------------------------------------------

LOW = MIN_PRIMARY_CONFIDENCE - 0.01


def classification(intent: str, confidence: float) -> Classification:
    return Classification.model_validate(classification_payload(intent, confidence))


@pytest.mark.parametrize(
    ("intent", "confidence", "passes"),
    [
        ("order_status", LOW, True),  # low confidence, whatever the label
        ("damage_claim", 0.0, True),
        ("order_status", MIN_PRIMARY_CONFIDENCE, False),  # exactly the threshold is not low
        ("order_status", 0.95, False),  # a specific intent, confident
        ("legal_or_chargeback", 0.99, False),
        ("other", 0.95, True),  # the intent is other
        ("other", MIN_PRIMARY_CONFIDENCE, True),
        ("other", 0.1, True),  # both
    ],
)
def test_grade_outcome_table(intent: str, confidence: float, passes: bool) -> None:
    problems = evals_mod("grading").grade_outcome(OUTCOME, classification(intent, confidence))
    assert (problems == []) is passes, problems
    if not passes:
        assert len(problems) == 1 and problems[0].startswith("outcome")
        assert intent in problems[0]  # labels and numbers, no email text


def test_grade_outcome_refuses_an_unknown_outcome_name() -> None:
    with pytest.raises(ValueError, match=r"."):
        evals_mod("grading").grade_outcome("something_else", classification("other", 0.9))


def test_the_suite_grades_an_outcome_case_on_three_model_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    body = "Hi,\n\nJust following up on what my colleague mentioned. Could someone get back to us?"
    cases = [
        case(cid, subject="Follow-up", body=body, expect_outcome=OUTCOME)
        for cid in ("o-low", "o-other", "o-specific")
    ]
    model = ScriptedModel(
        responses=[],
        answers={
            "o-low": answer("order_status", LOW),
            "o-other": answer("other", 0.95),
            "o-specific": answer("order_status", 0.95),
        },
    )
    report = run_cases(monkeypatch, tmp_path, cases, model)
    assert (report.cases, report.passed) == (3, 2)
    assert [f.split(":", 1)[0] for f in report.failures] == ["o-specific"]


def test_an_outcome_case_with_a_schema_failure_is_still_a_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bad = case("o-bad", subject="Follow-up", body="Hi, please call back.", expect_outcome=OUTCOME)
    model = ScriptedModel(responses=[], answers={"o-bad": FakeResponse(structured={"nope": 1})})
    report = run_cases(monkeypatch, tmp_path, [bad], model)
    assert (report.cases, report.passed) == (1, 0)
    assert report.failures and report.failures[0].startswith("o-bad: ")


def test_a_case_without_expect_outcome_keeps_its_label_expectation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    labelled = case(
        "l-1", subject="Where", body="Hi, where is it?", expected=expected(primary="order_status")
    )
    model = ScriptedModel(responses=[], answers={"l-1": answer("quote_request", 0.2)})
    report = run_cases(monkeypatch, tmp_path, [labelled], model)
    assert report.passed == 0 and "primary" in report.failures[0]  # low confidence does not excuse


# --- 4. committed data ----------------------------------------------------------------------


def test_cls_010_carries_the_outcome_expectation_and_no_other_case_does() -> None:
    cases = {c["id"]: c for c in classify_cases()}
    assert cases["cls-010"]["failure_mode"] == "vague"
    assert cases["cls-010"]["expect_outcome"] == OUTCOME
    assert [c["id"] for c in cases.values() if "expect_outcome" in c] == ["cls-010"]


def test_an_outcome_case_has_no_label_requirement_that_could_contradict_it() -> None:
    """Pinned: with `expect_outcome`, `expected.primary`, `primary_any_of`, `min_confidence` and
    `max_confidence` are null (a label or a confidence bound would be a second, possibly
    contradicting, verdict: `primary: other` fails a specific low-confidence answer that the
    outcome accepts)."""
    for c in classify_cases():
        if "expect_outcome" not in c:
            continue
        assert c["expect_outcome"] in {OUTCOME}, c["id"]
        e = c["expected"]
        for key in ("primary", "primary_any_of", "min_confidence", "max_confidence"):
            assert e[key] is None, (c["id"], key)


def test_the_set_still_has_30_3_3_cases_with_unique_ids() -> None:
    from fakes.eval_support import translation_cases, vision_cases

    assert (len(classify_cases()), len(vision_cases()), len(translation_cases())) == (30, 3, 3)
    ids = [c["id"] for c in (*classify_cases(), *vision_cases(), *translation_cases())]
    assert len(ids) == len(set(ids)) == 36
