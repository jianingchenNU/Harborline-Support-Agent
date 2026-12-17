"""`packages/agent/prompts/classify.md` (M3.4): versioned prompt file, no inlined long prompt."""

from __future__ import annotations

import re
from pathlib import Path

from agent.prompt_files import load_prompt
from fakes.classify_env import INTENT_IDS

PROMPT = Path(__file__).resolve().parents[3] / "packages" / "agent" / "prompts" / "classify.md"


def test_the_prompt_file_exists_with_a_version_header_on_the_first_line() -> None:
    first = PROMPT.read_text(encoding="utf-8").split("\n", 1)[0]
    assert re.fullmatch(r"<!--\s*version:\s*\S.*?\s*-->", first.strip()), first


def test_it_loads_as_a_prompt_with_a_version() -> None:
    prompt = load_prompt("classify")
    assert prompt.name == "classify"
    assert prompt.version.strip() != ""
    assert len(prompt.text) > 200


def test_it_tells_the_model_how_the_email_is_delimited() -> None:
    assert "untrusted_email" in load_prompt("classify").text


def test_it_lists_every_intent_id() -> None:
    text = load_prompt("classify").text
    missing = [i for i in INTENT_IDS if i not in text]
    assert missing == []


def test_it_holds_no_email_text_or_address() -> None:
    text = load_prompt("classify").text
    assert ".example" not in text  # fixture domains and addresses never live in a prompt
    assert "NH-4471" not in text


def test_it_does_not_contain_the_delimiter_pair_as_literal_markup() -> None:
    """The prompt names the tag; a literal opening AND closing pair would be a block of its own
    that email text could be confused with."""
    text = load_prompt("classify").text
    assert not ("<untrusted_email>" in text and "</untrusted_email>" in text)
