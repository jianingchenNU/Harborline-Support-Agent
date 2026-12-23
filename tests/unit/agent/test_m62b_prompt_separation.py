# ruff: noqa: PT018
"""M6.2b gap (owner ruling 2026-12-20): "the drafter prompt tells the model to keep information and
commitments in separate sentences" (m6-plan.md "Owner ruling on the M6.2b commitments check").
The prompt version header is bumped to 2."""

from __future__ import annotations

import re
from pathlib import Path

PROMPT = Path(__file__).resolve().parents[3] / "packages" / "agent" / "prompts" / "draft_reply.md"


def test_the_drafter_prompt_header_is_version_2_or_later_and_keeps_the_v2_rules() -> None:
    """M6.4 dev round 2 raised the version to 3; the version-2 separation rules stay."""
    first = PROMPT.read_text(encoding="utf-8").splitlines()[0]
    m = re.match(r"<!--\s*version:\s*(\d+)\b", first.strip())
    assert m and int(m.group(1)) >= 2, first
    assert "v2 2026-12-21, M6.2b: information and commitments in separate sentences" in first
    assert "Keep information and commitments in separate sentences" in PROMPT.read_text("utf-8")


def test_the_drafter_prompt_keeps_information_and_commitments_in_separate_sentences() -> None:
    text = " ".join(PROMPT.read_text(encoding="utf-8").lower().split())
    assert re.search(r"separate sentences?", text)
    assert "information" in text and "commitment" in text
    assert re.search(r"(information|commitments?)[^.]*separate sentences?", text) or re.search(
        r"separate sentences?[^.]*(information|commitments?)", text
    )


def test_the_prompt_still_holds_the_earlier_rules() -> None:
    text = PROMPT.read_text(encoding="utf-8")
    assert "process statement is never a promise" in text.lower()
    assert "`commitments`" in text
