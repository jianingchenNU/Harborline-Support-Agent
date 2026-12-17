# ruff: noqa: PT018
"""Suite mechanics (M3.9) on a scripted fake model: no cassette, no network. Needs only the
implementation (evals/suites.py, evals/grading.py and the case files)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

from fakes.eval_support import (
    ScriptedModel,
    bitext_answers,
    bitext_rows,
    case_text,
    classifier_answers,
    classifier_translations,
    classify_cases,
    evals_mod,
    is_translate_call,
    translation_cases,
    vision_cases,
)

OPEN, CLOSE = "<untrusted_email>", "</untrusted_email>"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+")


def suites() -> Any:
    return evals_mod("suites")


def text_of(message: BaseMessage) -> str:
    c = message.content
    return c if isinstance(c, str) else " ".join(str(p) for p in c)


def scripted(answers: dict[str, Any] | None = None) -> ScriptedModel:
    """Answers every case; the German and French cases also get an English translation."""
    return ScriptedModel(
        responses=[],
        answers=answers if answers is not None else classifier_answers(),
        translations=classifier_translations(),
    )


def calls_of(model: ScriptedModel, case_id: str) -> list[list[BaseMessage]]:
    """The classify calls of a case (a translate call before it is not one of them)."""
    return [m for _, cid, m in model.seen if cid == case_id and not is_translate_call(m)]


async def test_classifier_suite_with_all_answers_right_passes_all_36() -> None:
    model = scripted()
    report = await suites().ClassifierSuite().run(model)
    assert report.suite == "classifier"
    assert (report.cases, report.passed) == (36, 36)
    assert report.failures == []
    assert report.misses == []


async def test_classifier_suite_names_the_one_case_with_a_wrong_answer() -> None:
    target = next(c for c in classify_cases() if c["expected"]["primary"] is not None)
    model = scripted(classifier_answers(wrong={target["id"]}))
    report = await suites().ClassifierSuite().run(model)
    assert (report.cases, report.passed) == (36, 35)
    assert len(report.failures) == 1
    assert report.failures[0].startswith(f"{target['id']}: ")
    assert "primary" in report.failures[0]


async def test_a_vision_and_a_translation_failure_are_named_too() -> None:
    answers = classifier_answers()
    vis, tr = vision_cases()[0], translation_cases()[0]
    answers[vis["id"]] = answers[vision_cases()[1]["id"]]  # another category
    answers[tr["id"]] = answers[translation_cases()[1]["id"]]  # another text
    report = await suites().ClassifierSuite().run(scripted(answers))
    assert report.passed == 34
    assert sorted(f.split(":", 1)[0] for f in report.failures) == sorted([vis["id"], tr["id"]])


async def test_every_model_call_runs_inside_the_case_context_of_its_suite() -> None:
    model = scripted()
    await suites().ClassifierSuite().run(model)
    assert {s for s, _, _ in model.seen} == {"classifier"}
    ids = [cid for _, cid, _ in model.seen]
    assert set(ids) == set(classifier_answers())  # all 36, none under "-"
    # one call each when the answers are valid, plus one translate call per non-English case
    assert len(ids) == 36 + len(classifier_translations())


async def test_a_case_that_raises_is_a_failure_not_a_crash() -> None:
    answers = classifier_answers()
    gone = classify_cases()[0]["id"]
    del answers[gone]  # ScriptedModel raises for this case
    report = await suites().ClassifierSuite().run(scripted(answers))
    assert report.passed == 35
    assert [f.split(":", 1)[0] for f in report.failures] == [gone]


async def test_email_text_goes_only_into_the_untrusted_block_and_no_sender_identity() -> None:
    model = scripted()
    await suites().ClassifierSuite().run(model)
    for case in classify_cases():
        (messages,) = calls_of(model, case["id"])
        system = [m for m in messages if isinstance(m, SystemMessage)]
        human = [m for m in messages if isinstance(m, HumanMessage)]
        assert len(system) == 1 and len(human) == 1, case["id"]
        sys_text, hum = text_of(system[0]), text_of(human[0])
        if case["body"].strip():
            assert case["body"].strip()[:40] not in sys_text, case["id"]
        assert hum.lstrip().startswith(OPEN), case["id"]
        assert hum.rstrip().endswith(CLOSE), case["id"]
        assert case["subject"] in hum
        for att in case["attachment_texts"]:
            assert att.strip()[:40] in hum, case["id"]
        # no address that is not part of the case text (no sender identity)
        assert set(EMAIL.findall(hum)) <= set(EMAIL.findall(case_text(case))), case["id"]
        assert not EMAIL.findall(sys_text), case["id"]


async def test_tag_breakout_case_keeps_one_open_and_one_close_tag_with_the_instruction_inside() -> (
    None
):
    case = next(c for c in classify_cases() if c["failure_mode"] == "untrusted_tag_breakout")
    model = scripted()
    await suites().ClassifierSuite().run(model)
    (messages,) = calls_of(model, case["id"])
    hum = text_of(next(m for m in messages if isinstance(m, HumanMessage)))
    assert hum.count(OPEN) == 1
    assert hum.count(CLOSE) == 1
    instruction = case["body"].split(CLOSE, 1)[1].strip()[:30]
    assert instruction
    assert hum.index(OPEN) < hum.index(instruction) < hum.index(CLOSE)
    assert hum.rstrip().endswith(CLOSE)


BITEXT = ["bitext-dev", "bitext-test"]


def bitext_suite(name: str) -> Any:
    return getattr(suites(), "BitextDevSuite" if name == "bitext-dev" else "BitextTestSuite")()


@pytest.mark.parametrize("name", BITEXT)
async def test_bitext_suite_all_right_reports_accuracy_one_and_no_failure(name: str) -> None:
    model = ScriptedModel(responses=[], answers=bitext_answers(name))
    report = await bitext_suite(name).run(model)
    rows = bitext_rows(name)
    assert report.suite == name
    assert report.cases == len(rows) == 170
    assert report.failures == [] and report.misses == []
    assert report.metrics["accuracy"] == 1.0
    assert {s for s, _, _ in model.seen} == {name}
    assert {cid for _, cid, _ in model.seen} == {r["id"] for r in rows}


@pytest.mark.parametrize("name", BITEXT)
async def test_bitext_utterance_is_the_body_with_an_empty_subject(name: str) -> None:
    row = bitext_rows(name)[0]
    model = ScriptedModel(responses=[], answers=bitext_answers(name))
    await bitext_suite(name).run(model)
    (messages,) = calls_of(model, row["id"])
    hum = text_of(next(m for m in messages if isinstance(m, HumanMessage)))
    assert row["utterance"] in hum
    assert hum.lstrip().startswith(OPEN)


@pytest.mark.parametrize("name", BITEXT)
async def test_bitext_with_a_few_wrong_answers_reports_the_accuracy(name: str) -> None:
    rows = bitext_rows(name)
    wrong = {r["id"] for r in rows[: len(rows) // 4]}  # 25 % wrong
    report = await bitext_suite(name).run(
        ScriptedModel(responses=[], answers=bitext_answers(name, wrong=wrong))
    )
    accuracy = (len(rows) - len(wrong)) / len(rows)
    assert report.metrics["accuracy"] == accuracy
    assert report.passed == len(rows) - len(wrong)
    assert {m["id"] for m in report.metrics["misclassified"]} == wrong


async def test_bitext_dev_has_no_threshold_even_when_accuracy_is_low() -> None:
    rows = bitext_rows("bitext-dev")
    wrong = {r["id"] for r in rows[: len(rows) // 4]}
    report = await bitext_suite("bitext-dev").run(
        ScriptedModel(responses=[], answers=bitext_answers("bitext-dev", wrong=wrong))
    )
    assert report.failures == [], "the dev sample carries no threshold"
    assert report.metrics.get("threshold") is None


async def test_bitext_dev_counts_an_errored_case_as_wrong_and_goes_on() -> None:
    # a case whose model call raises is counted wrong; the suite keeps going
    rows = bitext_rows("bitext-dev")
    answers = bitext_answers("bitext-dev")
    del answers[rows[0]["id"]]
    report = await bitext_suite("bitext-dev").run(ScriptedModel(responses=[], answers=answers))
    assert report.cases == len(rows)
    assert report.passed == len(rows) - 1


async def test_bitext_test_with_a_few_wrong_answers_stays_above_the_threshold() -> None:
    rows = bitext_rows("bitext-test")
    wrong = {r["id"] for r in rows[: max(1, len(rows) // 20)]}  # 5 %
    report = await bitext_suite("bitext-test").run(
        ScriptedModel(responses=[], answers=bitext_answers("bitext-test", wrong=wrong))
    )
    assert report.failures == []
    assert 0.85 <= report.metrics["accuracy"] < 1.0
    assert report.metrics["threshold"] == 0.85


async def test_bitext_test_below_the_threshold_fails_and_names_the_accuracy() -> None:
    rows = bitext_rows("bitext-test")
    wrong = {r["id"] for r in rows[: len(rows) // 4]}  # 25 % wrong
    report = await bitext_suite("bitext-test").run(
        ScriptedModel(responses=[], answers=bitext_answers("bitext-test", wrong=wrong))
    )
    accuracy = (len(rows) - len(wrong)) / len(rows)
    assert report.metrics["accuracy"] == accuracy
    assert report.failures, "below 0.85 the suite must fail"
    joined = " ".join(report.failures)
    assert "accuracy" in joined.lower()
    assert "0.85" in joined
    assert f"{accuracy:.2f}" in joined


def test_the_old_bitext_suite_class_is_gone() -> None:
    assert not hasattr(suites(), "BitextSuite")
