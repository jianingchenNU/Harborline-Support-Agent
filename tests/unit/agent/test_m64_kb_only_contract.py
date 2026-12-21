# ruff: noqa: PT018, E501
"""M6.4 KB end-to-end dev round 2 (lead ruling): a KB-only draft declares its coverage.

A draft is KB-only when `needs_kb` holds and the run has no tool result, no verdict and no
executed action. Then the drafter answers with `KbDraftOutput` (`agent.drafting.models`):
`DraftOutput` plus `coverage: Literal["answered", "partly", "not_covered"]` (required, same
`extra="forbid"`), and its system message is the `draft_reply` prompt followed by the versioned
addendum `packages/agent/src/agent/prompts/draft_reply_kb_only.md`. Every other draft keeps
`DraftOutput` and the system message unchanged, so the committed reply-dev, reply-test and guard
cassettes (keyed by the request) keep replaying with 0 misses.

Pinned here (pure): the DraftOutput JSON schema snapshot, the shape of KbDraftOutput and the
addendum's header and rule. The behaviour is in tests/integration/test_m64_kb_only_draft_pg.py.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from fakes.llm_api import REPO

SNAPSHOT = Path(__file__).parent / "snapshots" / "draft_output.schema.json"
ADDENDUM = REPO / "packages" / "agent" / "prompts" / "draft_reply_kb_only.md"
COVERAGE = ["answered", "partly", "not_covered"]


def models() -> Any:
    import importlib

    return importlib.import_module("agent.drafting.models")


def test_the_draft_output_schema_is_the_one_the_committed_cassettes_were_recorded_with() -> None:
    """M6.5a changed this test (older test changed): the schema may now carry the required,
    nullable `handoff` (tests/unit/agent/test_m65_handoff_contract.py); every other property and
    the rest of the schema are the recorded snapshot's."""
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    schema = models().DraftOutput.model_json_schema()
    props = {k: v for k, v in schema["properties"].items() if k != "handoff"}
    assert props == snapshot["properties"]
    assert [r for r in schema["required"] if r != "handoff"] == snapshot["required"]
    assert {k: v for k, v in schema.items() if k not in ("properties", "required", "$defs")} == {
        k: v for k, v in snapshot.items() if k not in ("properties", "required", "$defs")
    }
    # M6.5c adds `decline` to the paragraph definition; nothing else of $defs may move
    defs = json.loads(json.dumps(schema.get("$defs") or {}))
    paragraph = defs.get("Paragraph", {})
    paragraph.get("properties", {}).pop("decline", None)
    paragraph["required"] = [r for r in paragraph.get("required", []) if r != "decline"]
    assert defs == snapshot.get("$defs")
    assert "coverage" not in schema["properties"]


def test_the_kb_draft_output_is_the_draft_output_plus_a_required_coverage() -> None:
    kb, base = models().KbDraftOutput, models().DraftOutput
    assert issubclass(kb, base)
    schema = kb.model_json_schema()
    assert set(schema["properties"]) == set(base.model_json_schema()["properties"]) | {"coverage"}
    assert set(schema["required"]) == set(base.model_json_schema()["required"]) | {"coverage"}
    assert schema["properties"]["coverage"]["enum"] == COVERAGE
    assert schema.get("additionalProperties") is False


def payload(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "language": "en",
        "paragraphs": [{"subtask": "other", "text": "x", "citations": [], "decline": None}],
        "commitments": [],
        "handoff": None,
        "coverage": "answered",
    }
    return {**base, **over}


@pytest.mark.parametrize("value", COVERAGE)
def test_each_coverage_value_parses(value: str) -> None:
    assert models().KbDraftOutput.model_validate(payload(coverage=value)).coverage == value


@pytest.mark.parametrize("value", ["covered", "", "Answered", None, 1])
def test_another_coverage_value_is_refused(value: Any) -> None:
    with pytest.raises(ValidationError):
        models().KbDraftOutput.model_validate(payload(coverage=value))


def test_a_kb_draft_without_coverage_is_refused_and_a_plain_draft_refuses_coverage() -> None:
    without = {k: v for k, v in payload().items() if k != "coverage"}
    with pytest.raises(ValidationError):
        models().KbDraftOutput.model_validate(without)
    with pytest.raises(ValidationError):
        models().DraftOutput.model_validate(payload())  # extra="forbid": the old schema is closed


def test_the_addendum_has_a_version_header_and_the_not_covered_rule() -> None:
    text = ADDENDUM.read_text(encoding="utf-8")
    assert re.match(r"<!--\s*version:\s*1\b.*-->", text.splitlines()[0]), text.splitlines()[0]
    flat = " ".join(text.split()).lower()
    for value in COVERAGE:
        assert value in flat
    assert re.search(
        r"not_covered[^.]*(context|retrieved|documents)[^.]*(does not|do not|not) (hold|contain|state)",
        flat,
    ) or ("when the context does not hold the answer" in flat)
    assert re.search(
        r"colleague will follow up[^.]*not_covered|not_covered[^.]*colleague will follow up", flat
    )
    assert re.search(r"related background", flat), (
        "a follow-up reply with background is not_covered"
    )


def test_the_addendum_loads_through_the_prompt_loader() -> None:
    from agent.prompt_files import load_prompt

    prompt = load_prompt("draft_reply_kb_only")
    assert prompt.version == "1" and "not_covered" in prompt.text


def test_the_base_prompt_does_not_mention_coverage() -> None:
    assert "coverage" not in (REPO / "packages" / "agent" / "prompts" / "draft_reply.md").read_text(
        encoding="utf-8"
    ), "the addendum, not the base prompt, carries the KB-only rule (cassette keys stay)"
