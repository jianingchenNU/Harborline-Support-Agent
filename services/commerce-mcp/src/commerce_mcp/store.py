"""commerce-mcp's own state (schema `mcp`, plan.md §10): idempotency rows, used approval-token
jtis, the append-only write audit, claim evidence, and the per-entity write lock.

Cross-system atomicity (contracts/mcp-tools.md): this store and the ERP share no transaction.
`begin_write` commits the pending idempotency row and the token's jti together BEFORE the ERP
call; the ERP ledger (`ErpGateway.lookup_idempotency`) is the source of truth for whether the
ERP write landed. A spent token is never re-armed.

`InMemoryMcpStore` serves tests and `ERP_ADAPTER=fake` dev runs; `PgMcpStore` is production.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from sqlalchemy import and_, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from commerce_mcp.db import approval_token_uses, claim_evidence, idempotency_keys, write_audit
from common.money import Money

IdemStatus = Literal["pending", "completed"]


class JtiAlreadyUsed(Exception):
    """The approval token's jti is already in `approval_token_uses`."""


class IdempotencyKeyExists(Exception):
    """An idempotency row with this key already exists (and may not be re-armed)."""


@dataclass(frozen=True, slots=True)
class IdemRecord:
    key: str
    tool: str
    payload_hash: str
    status: IdemStatus
    result: dict[str, Any] | None
    created_at: datetime
    # The policy decision the write was executed under (None for policy-less tools or a row
    # rebuilt from the ERP ledger); a recovery audits it so the auto cap stays fail-closed.
    decision: str | None = None


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One row of `mcp.write_audit`. `outcome` is "ok" or the error type of the failure."""

    at: datetime
    tool: str
    tier: str
    acting_buyer_id: str
    ticket_id: str
    idempotency_key: str
    entity_type: str
    entity_id: str
    outcome: str
    error_type: str | None
    decision: str | None
    policy_id: str | None
    policy_version: str | None
    rule_ids: Sequence[str] = field(default_factory=tuple[str, ...])
    approvers: Sequence[str] = field(default_factory=tuple[str, ...])
    jti: str | None = None
    apr_id: str | None = None
    amount_minor: int | None = None
    currency: str | None = None
    recovered: bool = False  # the result was recovered from the ERP ledger


class McpStore(Protocol):
    async def get_idempotency(self, key: str) -> IdemRecord | None: ...

    def entity_lock(
        self, entity_type: str, entity_id: str
    ) -> AbstractAsyncContextManager[None]: ...

    async def begin_write(
        self,
        *,
        key: str,
        tool: str,
        payload_hash: str,
        jti: str | None,
        apr_id: str | None,
        rearm_pending_before: datetime | None = None,
        decision: str | None = None,
    ) -> None:
        """One transaction: the pending idempotency row and (if `jti`) the token use.

        Raises `IdempotencyKeyExists` if the key exists, unless it is a pending row with the
        same payload hash created before `rearm_pending_before` (a write that is known not to
        have reached the ERP), which is re-armed. Raises `JtiAlreadyUsed` if the jti is spent.
        Either error leaves nothing behind."""
        ...

    async def complete_write(self, key: str, result: dict[str, Any]) -> None: ...
    async def is_jti_used(self, jti: str) -> bool: ...
    async def append_audit(self, entry: AuditEntry) -> None: ...
    async def auto_approved_total(self, buyer_id: str, since: datetime) -> list[Money]: ...
    async def record_claim_evidence(self, claim_id: str, uris: Sequence[str]) -> None: ...
    async def claim_evidence_count(self, claim_id: str) -> int: ...


def _now() -> datetime:
    return datetime.now(UTC)


def _counts_as_auto(entry: AuditEntry, buyer_id: str, since: datetime) -> bool:
    return (
        entry.acting_buyer_id == buyer_id
        and entry.at >= since
        and entry.outcome == "ok"
        and entry.decision == "auto_approve"
        and entry.amount_minor is not None
        and entry.currency is not None
    )


# --- in memory -----------------------------------------------------------------------------
class InMemoryMcpStore:
    """Same semantics as `PgMcpStore`, in process (one event loop)."""

    def __init__(self) -> None:
        self._idem: dict[str, IdemRecord] = {}
        self._jtis: dict[str, tuple[str | None, str]] = {}
        self.audit: list[AuditEntry] = []
        self._evidence: dict[str, set[str]] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    async def get_idempotency(self, key: str) -> IdemRecord | None:
        return self._idem.get(key)

    @asynccontextmanager
    async def entity_lock(self, entity_type: str, entity_id: str) -> AsyncGenerator[None]:
        lock = self._locks.setdefault((entity_type, entity_id), asyncio.Lock())
        async with lock:
            yield

    async def begin_write(
        self,
        *,
        key: str,
        tool: str,
        payload_hash: str,
        jti: str | None,
        apr_id: str | None,
        rearm_pending_before: datetime | None = None,
        decision: str | None = None,
    ) -> None:
        # No await between the checks and the inserts: atomic within the event loop.
        existing = self._idem.get(key)
        if existing is not None and not _rearmable(existing, payload_hash, rearm_pending_before):
            raise IdempotencyKeyExists(key)
        if jti is not None and jti in self._jtis:
            raise JtiAlreadyUsed(jti)
        now = _now()
        self._idem[key] = IdemRecord(
            key=key,
            tool=tool,
            payload_hash=payload_hash,
            status="pending",
            result=None,
            created_at=now,
            decision=decision,
        )
        if jti is not None:
            self._jtis[jti] = (apr_id, key)

    async def complete_write(self, key: str, result: dict[str, Any]) -> None:
        record = self._idem[key]
        self._idem[key] = replace(record, status="completed", result=dict(result))

    async def is_jti_used(self, jti: str) -> bool:
        return jti in self._jtis

    async def append_audit(self, entry: AuditEntry) -> None:
        self.audit.append(entry)

    async def auto_approved_total(self, buyer_id: str, since: datetime) -> list[Money]:
        return [
            Money(amount_minor=e.amount_minor, currency=e.currency)
            for e in self.audit
            if _counts_as_auto(e, buyer_id, since)
            and e.amount_minor is not None
            and e.currency is not None
        ]

    async def record_claim_evidence(self, claim_id: str, uris: Sequence[str]) -> None:
        self._evidence.setdefault(claim_id, set()).update(uris)

    async def claim_evidence_count(self, claim_id: str) -> int:
        return len(self._evidence.get(claim_id, ()))


def _rearmable(record: IdemRecord, payload_hash: str, before: datetime | None) -> bool:
    return (
        before is not None
        and record.status == "pending"
        and record.payload_hash == payload_hash
        and record.created_at < before
    )


# --- Postgres ------------------------------------------------------------------------------
class PgMcpStore:
    """Schema `mcp` over an async SQLAlchemy engine (asyncpg)."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def get_idempotency(self, key: str) -> IdemRecord | None:
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(select(idempotency_keys).where(idempotency_keys.c.key == key))
            ).first()
        if row is None:
            return None
        return IdemRecord(
            key=row.key,
            tool=row.tool,
            payload_hash=row.payload_hash,
            status=row.status,
            result=row.result,
            created_at=row.created_at,
            decision=row.decision,
        )

    @asynccontextmanager
    async def entity_lock(self, entity_type: str, entity_id: str) -> AsyncGenerator[None]:
        """Session-level advisory lock on a dedicated connection, held across the ERP call (the
        jti/pending commit happens inside it, so a transaction-level lock would end too early).
        """
        params = {"t": f"mcp:{entity_type}", "i": entity_id}
        async with self._engine.connect() as conn:
            await conn.execute(text("SELECT pg_advisory_lock(hashtext(:t), hashtext(:i))"), params)
            await conn.commit()
            try:
                yield
            finally:
                await _unlock(conn, params)

    async def begin_write(
        self,
        *,
        key: str,
        tool: str,
        payload_hash: str,
        jti: str | None,
        apr_id: str | None,
        rearm_pending_before: datetime | None = None,
        decision: str | None = None,
    ) -> None:
        now = _now()
        async with self._engine.begin() as conn:
            inserted = (
                await conn.execute(
                    insert(idempotency_keys)
                    .values(
                        key=key,
                        tool=tool,
                        payload_hash=payload_hash,
                        status="pending",
                        result=None,
                        created_at=now,
                        decision=decision,
                    )
                    .on_conflict_do_nothing(index_elements=["key"])
                    .returning(idempotency_keys.c.key)
                )
            ).first()
            if inserted is None:
                if rearm_pending_before is None:
                    raise IdempotencyKeyExists(key)
                rearmed = (
                    await conn.execute(
                        update(idempotency_keys)
                        .where(
                            and_(
                                idempotency_keys.c.key == key,
                                idempotency_keys.c.status == "pending",
                                idempotency_keys.c.payload_hash == payload_hash,
                                idempotency_keys.c.created_at < rearm_pending_before,
                            )
                        )
                        .values(created_at=now, decision=decision)
                        .returning(idempotency_keys.c.key)
                    )
                ).first()
                if rearmed is None:
                    raise IdempotencyKeyExists(key)
            if jti is not None:
                used = (
                    await conn.execute(
                        insert(approval_token_uses)
                        .values(jti=jti, apr_id=apr_id, idempotency_key=key, used_at=now)
                        .on_conflict_do_nothing(index_elements=["jti"])
                        .returning(approval_token_uses.c.jti)
                    )
                ).first()
                if used is None:
                    raise JtiAlreadyUsed(jti)  # rolls the pending row back too

    async def complete_write(self, key: str, result: dict[str, Any]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                update(idempotency_keys)
                .where(idempotency_keys.c.key == key)
                .values(status="completed", result=result, completed_at=_now())
            )

    async def is_jti_used(self, jti: str) -> bool:
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    select(approval_token_uses.c.jti).where(approval_token_uses.c.jti == jti)
                )
            ).first()
        return row is not None

    async def append_audit(self, entry: AuditEntry) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                write_audit.insert().values(
                    at=entry.at,
                    tool=entry.tool,
                    tier=entry.tier,
                    acting_buyer_id=entry.acting_buyer_id,
                    ticket_id=entry.ticket_id,
                    idempotency_key=entry.idempotency_key,
                    entity_type=entry.entity_type,
                    entity_id=entry.entity_id,
                    outcome=entry.outcome,
                    error_type=entry.error_type,
                    decision=entry.decision,
                    policy_id=entry.policy_id,
                    policy_version=entry.policy_version,
                    rule_ids=list(entry.rule_ids),
                    approvers=list(entry.approvers),
                    jti=entry.jti,
                    apr_id=entry.apr_id,
                    amount_minor=entry.amount_minor,
                    currency=entry.currency,
                    recovered=entry.recovered,
                )
            )

    async def auto_approved_total(self, buyer_id: str, since: datetime) -> list[Money]:
        c = write_audit.c
        query = select(c.amount_minor, c.currency).where(
            c.acting_buyer_id == buyer_id,
            c.at >= since,
            c.outcome == "ok",
            c.decision == "auto_approve",
            c.amount_minor.is_not(None),
            c.currency.is_not(None),
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        return [Money(amount_minor=int(r.amount_minor), currency=r.currency) for r in rows]

    async def record_claim_evidence(self, claim_id: str, uris: Sequence[str]) -> None:
        unique = sorted(set(uris))
        if not unique:
            return
        now = _now()
        async with self._engine.begin() as conn:
            await conn.execute(
                insert(claim_evidence)
                .values([{"claim_id": claim_id, "uri": u, "created_at": now} for u in unique])
                .on_conflict_do_nothing(index_elements=["claim_id", "uri"])
            )

    async def claim_evidence_count(self, claim_id: str) -> int:
        async with self._engine.connect() as conn:
            count = (
                await conn.execute(
                    select(func.count())
                    .select_from(claim_evidence)
                    .where(claim_evidence.c.claim_id == claim_id)
                )
            ).scalar_one()
        return int(count)


async def _unlock(conn: AsyncConnection, params: dict[str, str]) -> None:
    try:
        await conn.execute(text("SELECT pg_advisory_unlock(hashtext(:t), hashtext(:i))"), params)
        await conn.commit()
    except BaseException:
        # A lock we could not release must not go back to the pool with the connection:
        # closing the connection ends the session and with it the lock.
        await conn.invalidate()
        raise


__all__ = [
    "AuditEntry",
    "IdemRecord",
    "IdemStatus",
    "IdempotencyKeyExists",
    "InMemoryMcpStore",
    "JtiAlreadyUsed",
    "McpStore",
    "PgMcpStore",
]
