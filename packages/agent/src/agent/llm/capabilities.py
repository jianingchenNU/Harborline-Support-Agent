"""What each model accepts (SOP dev tuning 2, agent decision 2026-12-20).

Two facts decide the gather call (`agent.sop.gather`), both verified by the researcher on
2026-12-20:
- "claude-sonnet-5-5 rejects tool_choice {"type":"any"} and {"type":"tool",...} regardless of
  thinking (400 `tool_choice: type "tool" and "any" are not supported for this model.`,
  platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools#forcing-tool-use)";
- "Without a thinking field Sonnet 5.5 thinks (adaptive, effort high); {"type":"disabled"} and
  "enabled" are rejected; the off-equivalent is {"type":"between_tools"}, accepted at effort
  low/medium/high, no other fields (docs/en/models/sonnet-5-5/migration-guide)".
The fast model (claude-haiku-5-5) ran forced tool choice with thinking disabled (16/16 on dev).

Both answers fail closed for any other model id (exact match, no prefix or case folding): a
forced tool choice is never sent to a model not known to accept it ("auto" is always accepted),
and no thinking form is ever guessed (`UnknownModelCapabilities`, before any client is built).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

HAIKU_5_5 = "claude-haiku-5-5"
SONNET_5_5 = "claude-sonnet-5-5"

GatherToolChoice = Literal["any", "auto"]

# Models known to accept tool_choice {"type": "any"}.
_FORCED_TOOL_CHOICE: frozenset[str] = frozenset({HAIKU_5_5})

# The thinking field that turns thinking off (or its nearest equivalent) per model.
_THINKING_OFF: Mapping[str, str] = MappingProxyType(
    {
        HAIKU_5_5: "disabled",
        SONNET_5_5: "between_tools",  # "disabled" is rejected (400); see the module docstring
    }
)


class UnknownModelCapabilities(ValueError):
    """The model's thinking-off form is not known: no request is built with a guessed one."""


def supports_forced_tool_choice(model_id: str) -> bool:
    """True only for a model known to accept tool_choice "any" (fail closed)."""
    return model_id in _FORCED_TOOL_CHOICE


def thinking_off_param(model_id: str) -> dict[str, str]:
    """The `thinking` request field that turns the model's thinking off; a fresh dict."""
    try:
        kind = _THINKING_OFF[model_id]
    except KeyError:
        raise UnknownModelCapabilities(
            f"no known thinking-off form for model {model_id!r}"
        ) from None
    return {"type": kind}


def gather_tool_choice(model_id: str) -> GatherToolChoice:
    """`sop_gather`'s tool choice: "any" iff the model accepts a forced tool choice, else
    "auto" (then a turn may answer with text only; `sop_gather` treats it as finishing)."""
    return "any" if supports_forced_tool_choice(model_id) else "auto"


__all__ = [
    "HAIKU_5_5",
    "SONNET_5_5",
    "GatherToolChoice",
    "UnknownModelCapabilities",
    "gather_tool_choice",
    "supports_forced_tool_choice",
    "thinking_off_param",
]
