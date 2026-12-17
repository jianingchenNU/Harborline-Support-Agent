"""Node `guard_input`. M3.2: the FR-INT-04 loop guard on headers only (auto-replies, bulk mail).

The other input guards of plan §8 (injection, BEC, sanctions) arrive with their tasks.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig

from agent.deps import load_message, run_context
from agent.state import TicketState

NAME = "guard_input"
NOISE_PRECEDENCE = frozenset({"bulk", "auto_reply", "junk"})


def _values(headers: Mapping[str, Any], name: str) -> list[str]:
    """All values of header `name`, compared case-insensitively (names are stored as received)."""
    found: list[str] = []
    for key, value in headers.items():
        if key.strip().lower() != name:
            continue
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, Sequence):
            found.extend(str(v) for v in value)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return found


def is_auto_reply(headers: Mapping[str, Any]) -> bool:
    """FR-INT-04: `Auto-Submitted` other than `no`, `Precedence: bulk|auto_reply|junk`, or any
    `X-Autoreply` header (whatever its value)."""
    if _values(headers, "x-autoreply"):
        return True
    for value in _values(headers, "auto-submitted"):
        if value.split(";", 1)[0].strip().lower() != "no":
            return True
    return any(
        value.strip().lower() in NOISE_PRECEDENCE for value in _values(headers, "precedence")
    )


async def guard_input(state: TicketState, config: RunnableConfig) -> dict[str, Any]:
    ctx = run_context(config)
    message = await load_message(ctx.session, state)
    return {"path": [NAME], "auto_reply": is_auto_reply(message.headers)}


__all__ = ["NAME", "NOISE_PRECEDENCE", "guard_input", "is_auto_reply"]
