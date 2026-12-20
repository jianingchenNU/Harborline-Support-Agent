"""The step budget of one SOP run (FR-SOP-03): stop after `max_tool_calls` tool calls or
`max_idle_turns` turns in a row without new facts, reason `step_budget_exceeded`.

A proposed call counts whether it was sent or refused (a refused call is a turn the model
spent). A turn brings new facts when its tool result is a successful result whose content
differs from every earlier result of the run; a refused or failed call brings none.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any

from policy.sops.registry import SopSpec


@dataclass(frozen=True)
class Budget:
    max_tool_calls: int
    max_idle_turns: int
    tool_calls: int = 0
    idle_turns: int = 0

    @classmethod
    def new(cls, spec: SopSpec) -> Budget:
        return cls(max_tool_calls=spec.max_tool_calls, max_idle_turns=spec.max_idle_turns)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Budget:
        return cls(
            max_tool_calls=int(data["max_tool_calls"]),
            max_idle_turns=int(data["max_idle_turns"]),
            tool_calls=int(data["tool_calls"]),
            idle_turns=int(data["idle_turns"]),
        )

    def as_dict(self) -> dict[str, int]:
        return asdict(self)

    def allows_call(self) -> bool:
        return self.tool_calls < self.max_tool_calls

    def record(self, *, call_made: bool, new_facts: bool) -> Budget:
        return replace(
            self,
            tool_calls=self.tool_calls + (1 if call_made else 0),
            idle_turns=0 if new_facts else self.idle_turns + 1,
        )

    def idle_exceeded(self) -> bool:
        return self.idle_turns >= self.max_idle_turns


__all__ = ["Budget"]
