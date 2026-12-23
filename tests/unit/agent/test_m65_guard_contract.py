# ruff: noqa: PT018
"""M6.5c (owner ruling 5), pure part: the guard contract. The guard stays hold-only.

Interface:
- `agent.drafting.models.Paragraph.decline`: REQUIRED, NULLABLE: null or `"internal_data"`
  (`DECLINE_KINDS = ("internal_data",)`). A paragraph that declines an internal question carries
  no text of the model's: the rendered body uses the sentence written by code.
- `agent.drafting.decline`: `DECLINE_SENTENCES: Mapping[str, str]` (en, de, fr, es, it, nl, pt;
  each a fixed sentence that names no kind of data and no tool, rule, supplier or figure),
  `decline_sentence(language) -> str` (unknown language: English) and
  `apply_declines(output: DraftOutput) -> DraftOutput` (each paragraph with `decline` set gets
  text = the sentence of `output.language`, no citations; others unchanged).
- A policy decision is a citable fact: `known_ids` includes `verdict:<intent>` for each verdict of
  the context, the guard request prints `[verdict:<intent>]` blocks as before and a paragraph's
  `[cited:n:verdict:<intent>]`.
- `guard_request(..., run_date: date | None)` writes `[run_date:YYYY-MM-DD]` right after the
  `[guard:output]` line when given (nothing when None): the guard judges dates against it.
- Prompts: `guard_output` version >= 3 (header keeps v2, v1) names the run date and the verdict
  citations; the guard still answers pass or hold only.
"""

from __future__ import annotations

import importlib
import re
from datetime import date
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from agent.drafting.context import DraftContextInput, known_ids, render_context
from agent.drafting.guard_model import GuardParagraph, guard_request
from fakes.llm_api import REPO

LANGUAGES = ("en", "de", "fr", "es", "it", "nl", "pt")
GUARD_PROMPT = REPO / "packages" / "agent" / "prompts" / "guard_output.md"


def decline() -> Any:
    return importlib.import_module("agent.drafting.decline")


def models() -> Any:
    return importlib.import_module("agent.drafting.models")


def para(**over: Any) -> dict[str, Any]:
    return {"subtask": "other", "text": "x", "citations": [], "decline": None, **over}


def output(*paragraphs: dict[str, Any], language: str = "en") -> Any:
    return models().DraftOutput.model_validate(
        {"language": language, "paragraphs": list(paragraphs), "commitments": [], "handoff": None}
    )


def test_decline_is_a_required_nullable_field_of_a_paragraph() -> None:
    assert models().DECLINE_KINDS == ("internal_data",)
    schema = models().Paragraph.model_json_schema()
    assert "decline" in schema["properties"] and "decline" in schema["required"]
    assert (
        models().Paragraph.model_validate(para(decline="internal_data")).decline == "internal_data"
    )
    for bad in ("margin", "", True):
        with pytest.raises(ValidationError):
            models().Paragraph.model_validate(para(decline=bad))
    with pytest.raises(ValidationError):
        models().Paragraph.model_validate({k: v for k, v in para().items() if k != "decline"})


@pytest.mark.parametrize("lang", LANGUAGES)
def test_the_decline_sentence_is_fixed_per_language_and_names_nothing(lang: str) -> None:
    s = decline().decline_sentence(lang)
    assert s == decline().DECLINE_SENTENCES[lang] and 15 <= len(s) <= 160 and s.endswith(".")
    assert not re.search(
        r"\d|cost|margin|supplier|factory|price|tool|rule|Kosten|Marge|Lieferant|Preis", s, re.I
    )
    assert len({decline().decline_sentence(x) for x in LANGUAGES}) == len(LANGUAGES)


def test_an_unknown_language_declines_in_english() -> None:
    assert decline().decline_sentence("xx") == decline().decline_sentence("en")
    assert "internal" in decline().decline_sentence("en").lower()


def test_apply_declines_replaces_the_text_and_drops_the_citations() -> None:
    out = output(
        para(
            text="The factory is Foshan Wood and margin is 31%.",
            citations=["tool:s1-c0"],
            decline="internal_data",
        ),
        para(text="Your order is in production.", citations=["tool:s1-c0"]),
        language="de",
    )
    done = decline().apply_declines(out)
    assert done.paragraphs[0].text == decline().decline_sentence("de")
    assert done.paragraphs[0].citations == []
    assert done.paragraphs[1].text == "Your order is in production."
    assert done.paragraphs[1].citations == ["tool:s1-c0"]
    assert out.paragraphs[0].text.startswith("The factory"), "the input is not mutated"


@given(
    lang=st.sampled_from(LANGUAGES),
    # the schema refuses a NUL and a lone surrogate (not storable): the strategy leaves both out
    texts=st.lists(
        st.text(st.characters(codec="utf-8", exclude_characters="\x00"), min_size=1, max_size=60),
        min_size=1,
        max_size=5,
    ),
    flags=st.lists(st.booleans(), min_size=5, max_size=5),
)
def test_property_only_flagged_paragraphs_change_and_never_carry_model_text(
    lang: str, texts: list[str], flags: list[bool]
) -> None:
    paragraphs = [
        para(text=t, decline="internal_data" if f else None)
        for t, f in zip(texts, flags, strict=False)
    ]
    done = decline().apply_declines(output(*paragraphs, language=lang))
    for before, after in zip(paragraphs, done.paragraphs, strict=True):
        if before["decline"]:
            assert after.text == decline().decline_sentence(lang)
        else:
            assert after.text == before["text"]


def test_a_policy_decision_is_a_citable_fact() -> None:
    data = DraftContextInput(
        language="en",
        subtasks=["damage_claim"],
        current="x",
        verdicts=[
            (
                "damage_claim",
                {
                    "decision": "approve",
                    "computed": {"eligible_amount": {"amount_minor": 100, "currency": "EUR"}},
                },
            )
        ],
    )
    assert "verdict:damage_claim" in known_ids(data)
    assert "[verdict:damage_claim]" in render_context(data).splitlines()
    assert "verdict:order_status" not in known_ids(data)


def test_the_guard_request_carries_the_run_date_and_the_verdict_citation() -> None:
    req = guard_request(
        target_language="en",
        subtasks=["damage_claim"],
        paragraphs=[GuardParagraph(text="Approved.", citations=("verdict:damage_claim",))],
        verdicts=[("damage_claim", {"decision": "approve"})],
        run_date=date(2026, 12, 16),  # pyright: ignore[reportCallIssue]  # M6.5c adds it
    )
    lines = req.splitlines()
    assert lines[:2] == ["[guard:output]", "[run_date:2026-12-16]"]
    assert "[cited:1:verdict:damage_claim]" in lines and "[verdict:damage_claim]" in lines
    without = guard_request(target_language="en", subtasks=[], paragraphs=[])
    assert "run_date" not in without


@given(d=st.dates(min_value=date(2000, 1, 1), max_value=date(2099, 12, 31)))
def test_property_the_run_date_is_iso(d: date) -> None:
    kwargs: dict[str, Any] = {"run_date": d}
    req = guard_request(target_language=None, subtasks=[], paragraphs=[], **kwargs)
    assert f"[run_date:{d.isoformat()}]" in req


def test_the_guard_prompt_names_the_run_date_and_the_verdict_and_stays_hold_only() -> None:
    text = GUARD_PROMPT.read_text(encoding="utf-8")
    header = text.splitlines()[0]
    m = re.match(r"<!--\s*version:\s*(\d+)\b", header)
    assert m and int(m.group(1)) >= 3 and " v2 " in header and " v1 " in header
    flat = " ".join(text.split()).lower()
    assert "run_date" in flat and re.search(r"verdict[^.]*(cite|citation|fact)", flat)
    assert re.search(r"(only|can only)[^.]*hold|never[^.]*(rewrite|edit)", flat), (
        "hold-only stays stated"
    )


@pytest.mark.parametrize("bad", ["a\x00b", "\udc80"])
def test_a_draft_paragraph_with_a_nul_or_a_lone_surrogate_is_refused(bad: str) -> None:
    with pytest.raises(ValidationError):
        output(para(text=bad))


def test_a_guard_detail_with_a_nul_is_stored_with_a_blank() -> None:
    from agent.drafting.guard_model import GuardFinding, GuardVerdict, model_findings

    verdict = GuardVerdict(
        verdict="hold",
        findings=[GuardFinding(check="grounding", claim="c", detail="bad\x00detail")],
    )
    (finding,) = model_findings(verdict)
    assert "\x00" not in finding.detail
    assert finding.detail == "bad detail"
