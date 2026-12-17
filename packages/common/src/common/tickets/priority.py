"""Ticket priority (owner rulings 3 and 4, 2026-12-17).

The classifier proposes an urgency; code sets `tickets.priority`. The four urgency words of
contracts/agent-state.md are the four priority values, so the map is the identity. A priority
only ever goes up: `raise_priority` returns the higher of the two.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

PRIORITIES: tuple[str, ...] = ("low", "normal", "high", "critical")  # ascending
PRIORITY_BY_URGENCY: Mapping[str, str] = MappingProxyType({p: p for p in PRIORITIES})
_RANK: dict[str, int] = {p: i for i, p in enumerate(PRIORITIES)}


def priority_rank(priority: str) -> int:
    """Position in low < normal < high < critical; `KeyError` for any other word."""
    return _RANK[priority]


def raise_priority(current: str | None, proposed: str) -> str:
    """The higher of the two; `proposed` when there is no current priority."""
    if current is None:
        priority_rank(proposed)
        return proposed
    return proposed if priority_rank(proposed) > priority_rank(current) else current


__all__ = ["PRIORITIES", "PRIORITY_BY_URGENCY", "priority_rank", "raise_priority"]
