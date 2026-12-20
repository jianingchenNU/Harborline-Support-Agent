"""SOP dev tuning 2: what each model accepts (agent decision, 2026-12-20).

Researcher, verified 2026-12-20: "Sonnet 5.5 rejects tool_choice {"type":"any"} and
{"type":"tool",...} regardless of thinking: 400 `tool_choice: type "tool" and "any" are not
supported for this model.` (platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools
#forcing-tool-use)"; "Without a thinking field Sonnet 5.5 thinks (adaptive, effort high);
{"type":"disabled"} and {"type":"enabled"} are rejected (400); the off-equivalent is
{"type":"between_tools"}, accepted at effort low/medium/high, no other fields
(docs/en/models/sonnet-5-5/migration-guide, docs/en/build-with-claude/thinking-troubleshooting)".
The fast model (claude-haiku-5-5) ran forced tool choice with thinking disabled: 16/16 on dev.

Interface fixed for the implementer, `agent.llm.capabilities`:
- `supports_forced_tool_choice(model_id: str) -> bool`: True for claude-haiku-5-5, False for
  claude-sonnet-5-5 and for every unknown id (fail closed: "auto" is always accepted);
- `thinking_off_param(model_id: str) -> dict[str, str]`: {"type": "disabled"} for haiku,
  {"type": "between_tools"} for sonnet; an unknown id raises `UnknownModelCapabilities` (a
  `ValueError`), so no request is ever built with a guessed thinking form (fail closed);
- `gather_tool_choice(model_id: str) -> Literal["any", "auto"]`: "any" iff forcing is supported.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st


class _Lazy:
    """The module under test, imported on first use (so a missing module fails each test)."""

    def __getattr__(self, name: str) -> Any:
        return getattr(importlib.import_module("agent.llm.capabilities"), name)


caps: Any = _Lazy()


HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-5"
UNKNOWN_IDS = ["claude-opus-9", "gpt-x", "", "claude-haiku-5-5-preview", "CLAUDE-SONNET-5-5"]


def test_haiku_allows_forced_tool_choice_and_turns_thinking_off_with_disabled() -> None:
    assert caps.supports_forced_tool_choice(HAIKU) is True
    assert caps.thinking_off_param(HAIKU) == {"type": "disabled"}
    assert caps.gather_tool_choice(HAIKU) == "any"


def test_sonnet_forbids_forced_tool_choice_and_turns_thinking_off_with_between_tools() -> None:
    assert caps.supports_forced_tool_choice(SONNET) is False
    assert caps.thinking_off_param(SONNET) == {"type": "between_tools"}
    assert caps.gather_tool_choice(SONNET) == "auto"


@pytest.mark.parametrize("model_id", UNKNOWN_IDS)
def test_an_unknown_model_does_not_support_forcing_and_has_no_thinking_off_form(
    model_id: str,
) -> None:
    assert caps.supports_forced_tool_choice(model_id) is False
    assert caps.gather_tool_choice(model_id) == "auto"
    with pytest.raises(caps.UnknownModelCapabilities):
        caps.thinking_off_param(model_id)
    assert issubclass(caps.UnknownModelCapabilities, ValueError)


@given(st.text(max_size=40).filter(lambda t: t not in {HAIKU, SONNET}))
def test_only_the_two_known_models_are_ever_forced_or_given_a_thinking_form(model_id: str) -> None:
    assert caps.supports_forced_tool_choice(model_id) is False
    with pytest.raises(caps.UnknownModelCapabilities):
        caps.thinking_off_param(model_id)


def test_sonnet_never_gets_the_disabled_or_enabled_forms() -> None:
    form: dict[str, Any] = caps.thinking_off_param(SONNET)
    assert form["type"] not in {"disabled", "enabled"}
    assert set(form) == {"type"}  # no other fields
