"""The pure rules of the approval SLA (m5b-plan §7.2; M5.6).

- `due_steps`: which SLA steps are due at `now` — "remind" from `remind_at` (50 % of the SLA),
  "reassign" from `due_at` (100 %); both boundaries inclusive. Timestamps must be aware.
- `missing_roles`: the required roles whose key is not given yet, in the fixed order finance,
  supervisor.
- `reassignment_pools`: the pools a request is reassigned to at the due time: those of the
  missing roles only (S9, ambiguity A-1) — never a pool whose members cannot give a missing key.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

REMIND = "remind"
REASSIGN = "reassign"
ROLE_ORDER: tuple[str, ...] = ("finance", "supervisor")


def _aware(*moments: datetime) -> None:
    for moment in moments:
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("naive timestamp: the SLA rules need aware datetimes")


def due_steps(now: datetime, remind_at: datetime, due_at: datetime) -> list[str]:
    """The SLA steps due at `now`, in order ([], ["remind"] or ["remind", "reassign"])."""
    _aware(now, remind_at, due_at)
    if now < remind_at:
        return []
    if now < due_at:
        return [REMIND]
    return [REMIND, REASSIGN]


def missing_roles(required: Iterable[str], given: Iterable[str]) -> list[str]:
    """The required roles without a key yet, finance before supervisor, each once."""
    need, have = set(required), set(given)
    return [role for role in ROLE_ORDER if role in need and role not in have]


def reassignment_pools(required: Iterable[str], given: Iterable[str]) -> list[str]:
    """`pool:<role>` of every missing role, in the order of `missing_roles`."""
    return [f"pool:{role}" for role in missing_roles(required, given)]


__all__ = ["REASSIGN", "REMIND", "ROLE_ORDER", "due_steps", "missing_roles", "reassignment_pools"]
