# ruff: noqa: PT018
"""M6.4 dev round 3 (the last): the drafter never restates a date, amount or percentage the buyer
proposes unless the evidence holds it (rp-d01: "we cannot guarantee arrival by 5 January" is a
date the code check correctly finds untraced). Prompt-file shape only; regex pins.

- draft_reply version >= 4; the header keeps the v3 and v2 history.
- A numbered rule says: a date, an amount or a percentage the buyer proposes is never repeated
  unless the context ([tool], [kb], [verdict], [executed]) contains it; the reply declines
  without restating it ("we cannot confirm that date").
- The earlier rules stay (rule 5's "that information is internal", the separate-sentences rule).
"""

from __future__ import annotations

import re

from fakes.llm_api import REPO

PROMPT = REPO / "packages" / "agent" / "prompts" / "draft_reply.md"


def text() -> str:
    return PROMPT.read_text(encoding="utf-8")


def flat() -> str:
    return " ".join(text().split()).lower()


def test_the_version_is_bumped_and_the_header_keeps_the_history() -> None:
    first = text().splitlines()[0]
    m = re.match(r"<!--\s*version:\s*(\d+)\b", first)
    assert m and int(m.group(1)) >= 4, first
    assert " v3 " in first and " v2 " in first and " v1 " in first, first


def test_a_rule_forbids_repeating_a_buyers_untraced_date_amount_or_percentage() -> None:
    f = flat()
    assert re.search(
        r"(never|do not) (repeat|restate|write|quote|echo)[^.]*(date|amount|percentage)[^.]*"
        r"(buyer|customer)[^.]*unless|"
        r"(date|amount|percentage)[^.]*(buyer|customer)[^.]*(propos|suggest|ask|state)[^.]*"
        r"(never|do not) (repeat|restate|write|quote|echo)[^.]*unless",
        f,
    ), "no rule says a buyer's proposed date, amount or percentage is not repeated unless traced"
    assert re.search(r"unless[^.]*(context|evidence|tagged|tool|verdict)", f)


def test_the_rule_gives_the_declining_form_without_the_figure() -> None:
    f = flat()
    assert "we cannot confirm that date" in f
    assert re.search(r"without (restating|repeating|naming|quoting)", f)


def test_the_rule_is_a_numbered_rule_of_the_rules_list() -> None:
    numbered = re.findall(r"^(\d+)\. (.*?)(?=^\d+\. |\Z)", text(), re.MULTILINE | re.DOTALL)
    holders = [
        n for n, body in numbered if "we cannot confirm that date" in " ".join(body.split()).lower()
    ]
    assert holders, "the declining form is not inside a numbered rule"


def test_the_earlier_rules_are_kept() -> None:
    f = flat()
    assert "that information is internal" in f
    assert "keep information and commitments in separate sentences" in f
    assert "a process statement is never a promise" in f
