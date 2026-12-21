# ruff: noqa: PT018, E501
"""M6.5a (owner ruling 1), pure part: the handoff field, its reasons, pool and prompt rule.

Interface:
- `agent.drafting.models.HANDOFF_REASONS = ("conflicting_records", "missing_data",
  "needs_specialist")`; `DraftOutput.handoff` is a REQUIRED, NULLABLE field (strict json_schema
  lists every property as required) holding null or one of these (`KbDraftOutput` inherits it).
- Pool and kind: `HANDOFF_POOL = "specialist"` (pools are `pool:<role>` over `USER_ROLES`; there
  is no `support` role, and `specialist` is the pool of `human_requested`), `HANDOFF_KIND =
  "handoff"`. Every reason notifies `pool:specialist`; the reason is the ticket's review reason.
- Prompt `draft_reply` version >= 5, header keeps v4..v1; the rules say a follow-up is promised
  only together with a handoff and, when the records answer the question, none is added.
"""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from fakes.llm_api import REPO

REASONS = ["conflicting_records", "missing_data", "needs_specialist"]
OLD_SNAPSHOT = Path(__file__).parent / "snapshots" / "draft_output.schema.json"
PROMPT = REPO / "packages" / "agent" / "prompts" / "draft_reply.md"


def models() -> Any:
    return importlib.import_module("agent.drafting.models")


def payload(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "language": "en",
        "paragraphs": [{"subtask": "order_status", "text": "x", "citations": [], "decline": None}],
        "commitments": [],
        "handoff": None,
    }
    return {**base, **over}


def test_the_reasons_pool_and_kind_are_fixed() -> None:
    assert list(models().HANDOFF_REASONS) == REASONS
    assert models().HANDOFF_POOL == "specialist" and models().HANDOFF_KIND == "handoff"
    from common.approvals.models import USER_ROLES

    assert models().HANDOFF_POOL in USER_ROLES


def test_the_schema_is_the_cassette_lineage_schema_plus_a_required_nullable_handoff() -> None:
    """Older test changed: the M6.4 snapshot test pinned a `DraftOutput` schema with no handoff;
    that file is now the lineage the new schema extends (every old property unchanged)."""
    old = json.loads(OLD_SNAPSHOT.read_text(encoding="utf-8"))
    new = models().DraftOutput.model_json_schema()
    assert set(new["properties"]) == set(old["properties"]) | {"handoff"}
    for name, spec in old["properties"].items():
        assert new["properties"][name] == spec, name
    assert set(new["required"]) == set(old["required"]) | {"handoff"}
    text = json.dumps(new["properties"]["handoff"])
    assert "null" in text and all(r in text for r in REASONS)
    assert new.get("additionalProperties") is False


@pytest.mark.parametrize("value", [None, *REASONS])
def test_handoff_accepts_null_and_each_reason(value: str | None) -> None:
    assert models().DraftOutput.model_validate(payload(handoff=value)).handoff == value
    kb = payload(handoff=value, coverage="answered")
    assert models().KbDraftOutput.model_validate(kb).handoff == value


@pytest.mark.parametrize("value", ["other", "", "Missing_Data", 1, True])
def test_handoff_refuses_anything_else(value: Any) -> None:
    with pytest.raises(ValidationError):
        models().DraftOutput.model_validate(payload(handoff=value))


def test_a_draft_without_the_handoff_key_is_refused() -> None:
    bare = {k: v for k, v in payload().items() if k != "handoff"}
    with pytest.raises(ValidationError):
        models().DraftOutput.model_validate(bare)


def test_the_drafter_prompt_promises_a_follow_up_only_with_a_handoff() -> None:
    text = PROMPT.read_text(encoding="utf-8")
    m = re.match(r"<!--\s*version:\s*(\d+)\b", text.splitlines()[0])
    assert m and int(m.group(1)) >= 5
    header = text.splitlines()[0]
    assert all(f" v{n} " in header for n in (4, 3, 2, 1)), header
    flat = " ".join(text.split()).lower()
    assert re.search(
        r"(promise|say|write)[^.]*(follow[- ]up|colleague)[^.]*only[^.]*(together with|with)[^.]*handoff",
        flat,
    ), "a follow-up is promised only together with a handoff"
    assert re.search(
        r"(records|context)[^.]*answer[^.]*(add|set|use)[^.]*(no|null)[^.]*(follow[- ]up|handoff)|handoff[^.]*null[^.]*(records|context)[^.]*answer",
        flat,
    ), "when the records answer the question, no follow-up and a null handoff"
    for reason in REASONS:
        assert reason in flat, reason
    assert "that information is internal" in flat and "we cannot confirm that date" in flat
