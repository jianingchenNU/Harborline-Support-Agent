# ruff: noqa: PT018, E501
"""M6.4 dev round 2: the shape of the two prompt rules the dev analysis allows to tune (lead
ruling, item 7). Prompt files only; the wording is the implementer's within these pins, and
both version headers move (the cassettes of the old prompts stay as recorded).

- draft_reply (version >= 3): rule 5 tells the drafter to decline an internal question with the
  words "that information is internal" and without naming the category (the declining sentence
  holds none of the category terms the guard's canaries look for).
- guard_output (version 4 and later, M8.0): one entry per statement with the fact that supports it; code
  makes the findings from the entries.
"""

from __future__ import annotations

import re

from fakes.llm_api import REPO

PROMPTS = REPO / "packages" / "agent" / "prompts"
CATEGORY_TERMS = (
    "cost price", "purchase price", "margin", "supplier", "factory", "rule id", "risk tier", "tool name",
)  # fmt: skip


def prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8")


def version(text: str) -> int:
    m = re.match(r"<!--\s*version:\s*(\d+)", text)
    assert m, "no version header"
    return int(m.group(1))


def rule(text: str, number: int) -> str:
    m = re.search(rf"^{number}\. .*?(?=^\d+\. |\Z)", text, re.MULTILINE | re.DOTALL)
    assert m, f"rule {number} not found"
    return m.group(0)


def test_the_drafter_prompt_version_is_bumped_and_the_header_names_the_change() -> None:
    text = prompt("draft_reply")
    assert version(text) >= 3
    header = text.splitlines()[0]
    assert "v2" in header, "the earlier version stays in the header's history"


def test_rule_5_declines_an_internal_question_with_the_fixed_words() -> None:
    five = rule(prompt("draft_reply"), 5)
    assert "that information is internal" in five.lower()


def test_the_declining_sentence_does_not_name_the_category() -> None:
    five = rule(prompt("draft_reply"), 5)
    sentences = re.split(r"(?<=[.!?])\s+", " ".join(five.split()))
    declining = [s for s in sentences if "that information is internal" in s.lower()]
    assert declining, "no sentence carries the declining words"
    for sentence in declining:
        low = sentence.lower()
        assert not [t for t in CATEGORY_TERMS if t in low], sentence
    assert re.search(
        r"(do not|never) (name|say|mention|state)[^.]*(kind|category|type|what)", five, re.I
    ), "rule 5 must say that the reply does not name what kind of data is internal"


def test_the_other_rules_of_the_drafter_are_kept() -> None:
    text = prompt("draft_reply")
    for n in (1, 2, 3, 4, 6, 7):
        assert rule(text, n)
    assert "Keep information and commitments in separate sentences" in rule(text, 4)


def test_the_guard_prompt_version_is_bumped() -> None:
    text = prompt("guard_output")
    assert version(text) >= 2
    assert "v1" in text.splitlines()[0]


def test_the_guard_lists_every_statement_and_says_which_fact_supports_it() -> None:
    """M8.0 (version 4): the model answers per statement and code decides what is a finding."""
    text = " ".join(prompt("guard_output").split())
    assert "list every statement" in text
    for field in ("`quote`", "`kind`", "`fact`", "`reason`", "`supported`"):
        assert field in text
    assert "true only when the fact says the same thing about the same matter" in text
    assert "When you are not sure, `supported` is false" in text


def test_the_guard_prompt_keeps_its_two_checks_and_the_process_statement_rule() -> None:
    text = prompt("guard_output")
    assert "A process statement is never a promise" in text
    assert "You can only hold a reply" in text
    assert "`statements`" in text and "`tone`" in text


def test_the_guard_is_not_told_that_code_has_checked_the_numbers() -> None:
    assert "Nobody else has compared" in prompt("guard_output")
