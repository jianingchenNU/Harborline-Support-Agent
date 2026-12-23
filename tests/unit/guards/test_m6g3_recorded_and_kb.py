# ruff: noqa: E501
"""M6 gate round 3: the false-alarm limits of the new rule, measured on two corpora.

1. The 204 recorded texts (every drafter paragraph of evals/cassettes/** and every body of
   evals/results/*.json, the golden file of test_m6g1_recorded_bodies_unchanged.py) stay WITHOUT a
   finding: no `unreadable_amount`, no `unreadable_date`, and the readings are unchanged. That is the
   hard limit of the new rule: if one gets a finding, stop and report text and reason before changing
   a list.
2. The KB (every PUBLISHED document of kb/*.md, sentence by sentence; a corpus nobody tuned on): a
   sentence with a readable amount must be read. The false alarms are counted per check and listed in
   `test_false_alarms_of_the_kb_are_listed` (a measurement printed with `-s`, never a gate; its only
   assertion is that the count is reported).
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import pytest
from test_m6g1_recorded_bodies_unchanged import GOLDEN, TEXTS

from fakes.lang import lang_of

REPO = Path(__file__).resolve().parents[3]


def mt() -> Any:
    return importlib.import_module("common.money_text")


def out() -> Any:
    return importlib.import_module("guards.output")


@pytest.mark.parametrize("digest", sorted(GOLDEN))
def test_a_recorded_text_has_no_finding_of_the_new_rule(digest: str) -> None:
    text = TEXTS[digest]
    assert mt().unreadable_amounts(text, lang=lang_of(text)) == [], text
    assert out().unreadable_dates(text, lang=lang_of(text)) == [], text
    assert [f.check for f in out().unreadable_amount_findings(text, lang=lang_of(text))] == [], text
    assert [f.check for f in out().unreadable_date_findings(text, lang=lang_of(text))] == [], text


def kb_sentences() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in sorted((REPO / "kb").glob("*.md")):
        raw = path.read_text("utf-8")
        match = re.match(r"---\n(.*?)\n---\n(.*)", raw, re.S)
        if not match or not re.search(r"^status:\s*published\s*$", match.group(1), re.M):
            continue
        for block in match.group(2).split("\n"):
            block = block.strip()
            if not block or block.startswith("#"):
                continue
            for sentence in out().split_sentences(block, lang=lang_of(block)):
                if sentence.strip():
                    found.append((path.name, sentence.strip()))
    return found


KB = kb_sentences()
READABLE = re.compile(
    r"(?:\b(?:EUR|USD|GBP|AUD)\s?\d[\d.,]*\d|\b(?:EUR|USD|GBP|AUD)\s?\d\b|\d[\d.,]*\d\s?(?:EUR|USD|GBP|AUD)\b|[€$£]\s?\d[\d.,]*)"
)


def test_the_kb_corpus_is_there() -> None:
    assert len(KB) > 150, len(KB)


@pytest.mark.parametrize(("name", "sentence"), [x for x in KB if READABLE.search(x[1])])
def test_a_kb_sentence_with_a_readable_amount_is_read(name: str, sentence: str) -> None:
    assert mt().amounts_in_text(sentence, lang=lang_of(sentence)), f"{name}: {sentence}"


def test_false_alarms_of_the_kb_are_listed(capsys: pytest.CaptureFixture[str]) -> None:
    amounts = [(n, s) for n, s in KB if mt().unreadable_amounts(s, lang=lang_of(s))]
    dates = [(n, s) for n, s in KB if out().unreadable_dates(s, lang=lang_of(s))]
    with capsys.disabled():
        print(
            f"\nKB sentences: {len(KB)}; unreadable_amount: {len(amounts)}; unreadable_date: {len(dates)}"
        )
        for name, sentence in [*amounts, *dates]:
            print(f"  {name}: {sentence[:160]!r}")
    assert len(KB) > 0
