"""Approval keys of a request revision (m5b-plan §2.5, §3.3).

A key is a decision row with a `role_key` (`approve` or `edit`). Per (request, revision, role)
the key rows form one chain (migration 0007): the first key, then at most one replacement per
row; the last row of the chain is the role's current key. It counts only while its giver is
active, still holds the role, and the PAT recorded on the row is neither revoked nor expired
(S10). A key found invalid once stays invalid: its `approval.key_invalidated` event is the
record (written once per decision row).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

KEY_ORDER = ("finance", "supervisor")  # "the first missing role in the order finance, supervisor"
KEY_INVALIDATED = "approval.key_invalidated"

_KEY_ROWS = text(
    "SELECT d.approval_id, d.revision, d.id, d.user_id, d.role_key, d.decision,"
    " d.pat_id, d.replaces_decision_id, d.at,"
    " u.active, u.roles, p.revoked_at, p.expires_at"
    " FROM app.approval_decisions d"
    " JOIN app.users u ON u.id = d.user_id"
    " JOIN app.personal_access_tokens p ON p.id = d.pat_id"
    " WHERE d.approval_id = ANY(CAST(:approval_ids AS uuid[]))"
    " AND d.decision IN ('approve', 'edit')"
    " ORDER BY d.at, d.id"
)
_RECORDED = text(
    "SELECT payload ->> 'decision_id' AS decision_id FROM app.ticket_events"
    " WHERE ticket_id = ANY(CAST(:ticket_ids AS uuid[])) AND type = :type"
)


@dataclass(frozen=True, slots=True)
class Key:
    decision_id: UUID
    user_id: UUID
    role_key: str
    at: datetime
    cause: str | None  # why the key does not count; None = it counts
    recorded: bool  # the invalidation already has its event


@dataclass(slots=True)
class KeyState:
    heads: dict[str, Key] = field(default_factory=dict[str, Key])  # role -> current key
    givers: set[UUID] = field(default_factory=set[UUID])  # users with a key row this revision

    @property
    def valid(self) -> dict[str, Key]:
        return {role: k for role, k in self.heads.items() if k.cause is None}

    def given(self) -> list[str]:
        return sorted(self.valid)

    def missing(self, required: Sequence[str]) -> list[str]:
        return sorted(set(required) - set(self.valid))

    def new_invalidations(self) -> list[Key]:
        return [k for k in self.heads.values() if k.cause is not None and not k.recorded]

    def approvers(self) -> list[Key]:
        """The counting keys in the order they were given."""
        return sorted(self.valid.values(), key=lambda k: (k.at, str(k.decision_id)))


def _cause(
    *,
    role: str,
    active: bool,
    roles: Sequence[str],
    revoked_at: datetime | None,
    expires_at: datetime,
    now: datetime,
) -> str | None:
    if not active:
        return "deactivated"
    if role not in roles:
        return "role_removed"
    if revoked_at is not None:
        return "pat_revoked"
    if expires_at <= now:
        return "pat_expired"
    return None


def is_overdue(status: str, due_at: datetime, now: datetime) -> bool:
    """Due (the moment itself included, as in the SLA cron) and still waiting for a decision."""
    return status == "awaiting_approval" and due_at <= now


async def key_state(
    session: AsyncSession,
    *,
    approval_id: UUID,
    ticket_id: UUID,
    revision: int,
    now: datetime,
) -> KeyState:
    states = await key_states(session, [(approval_id, ticket_id, revision)], now=now)
    return states[approval_id]


async def key_states(
    session: AsyncSession, requests: Sequence[tuple[UUID, UUID, int]], *, now: datetime
) -> dict[UUID, KeyState]:
    """The keys of some requests, each (approval id, ticket id, revision), by approval id: two
    statements for any number of requests."""
    if not requests:
        return {}
    revisions = {approval_id: revision for approval_id, _, revision in requests}
    keys: dict[UUID, list[Any]] = {approval_id: [] for approval_id in revisions}
    for r in await session.execute(_KEY_ROWS, {"approval_ids": list(revisions)}):
        if r.revision == revisions[r.approval_id]:
            keys[r.approval_id].append(r)
    invalidated = await session.execute(
        _RECORDED,
        {"ticket_ids": list({t for _, t, _ in requests}), "type": KEY_INVALIDATED},
    )
    recorded = {r.decision_id for r in invalidated}  # ids of decisions, so of one request each
    return {approval_id: _state(rows, recorded, now) for approval_id, rows in keys.items()}


def _state(rows: Sequence[Any], recorded: set[str], now: datetime) -> KeyState:
    state = KeyState()
    replaced = {r.replaces_decision_id for r in rows if r.replaces_decision_id is not None}
    for r in rows:
        state.givers.add(r.user_id)
        if r.role_key is None or r.id in replaced:
            continue
        was_recorded = str(r.id) in recorded
        cause = _cause(
            role=r.role_key,
            active=r.active,
            roles=r.roles,
            revoked_at=r.revoked_at,
            expires_at=r.expires_at,
            now=now,
        )
        if cause is None and was_recorded:
            cause = "invalidated_earlier"
        state.heads[r.role_key] = Key(r.id, r.user_id, r.role_key, r.at, cause, was_recorded)
    return state


def key_to_give(user_roles: frozenset[str], required: Sequence[str], state: KeyState) -> str | None:
    """The key a user gives: the first missing required role (finance, supervisor) they hold."""
    missing = set(state.missing(required))
    for role in KEY_ORDER:
        if role in user_roles and role in missing:
            return role
    return None


__all__ = [
    "KEY_INVALIDATED",
    "KEY_ORDER",
    "Key",
    "KeyState",
    "is_overdue",
    "key_state",
    "key_states",
    "key_to_give",
]
