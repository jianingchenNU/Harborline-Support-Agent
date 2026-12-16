"""commerce-mcp's own state (schema `mcp`, plan.md §10): idempotency rows, used approval-token
jtis, the append-only write audit, claim evidence, and the per-entity write lock.

Cross-system atomicity (contracts/mcp-tools.md): this store and the ERP share no transaction.
`begin_write` commits the pending idempotency row and the token's jti together BEFORE the ERP
call; the ERP ledger (`ErpGateway.lookup_idempotency`) is the source of truth for whether the
ERP write landed. A spent token is never re-armed.

`complete_write(key, result, audit=entry)` writes the completion and its audit row in ONE
transaction (M2 gate G5): a completed row always has its audit row, and a failing audit insert
leaves the row pending (the ERP ledger then completes it on the retry).

The 30-day auto-approval cap (`auto_approved_total`, G4) counts, once per idempotency key, the
rows begun with decision `auto_approve` (pending ones are reservations) and the ok
`auto_approve` audit rows of keys without such a row (e.g. recovered after the mcp DB was lost).

`InMemoryMcpStore` serves tests and `ERP_ADAPTER=fake` dev runs; `PgMcpStore` is production
(runtime role `mcp_app`: SELECT/INSERT/UPDATE on idempotency_keys, SELECT/INSERT on the other
tables; the schema owner `mcp` only runs migrations, plan §9/§10).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from sqlalchemy import and_, exists, func, select, text, union_all, update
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
    # The acting buyer and the money moved (money tools): an `auto_approve` row is a
    # reservation against the buyer's 30-day auto-approval cap from begin_write on (G4).
    buyer_id: str | None = None
    amount: Money | None = None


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
        buyer_id: str | None = None,
        amount: Money | None = None,
    ) -> None:
        """One transaction: the pending idempotency row and (if `jti`) the token use.

        Raises `IdempotencyKeyExists` if the key exists, unless it is a pending row with the
        same payload hash created before `rearm_pending_before` (a write that is known not to
        have reached the ERP), which is re-armed. Raises `JtiAlreadyUsed` if the jti is spent.
        Either error leaves nothing behind."""
        ...

    async def complete_write(
        self, key: str, result: dict[str, Any], *, audit: AuditEntry | None = None
    ) -> None:
        """Mark the row completed with `result` and (if given) insert `audit`, in ONE
        transaction: if the audit insert fails, the row stays pending."""
        ...

    async def is_jti_used(self, jti: str) -> bool: ...
    async def append_audit(self, entry: AuditEntry) -> None: ...
    async def has_audit(self, key: str) -> bool:
        """Whether any write_audit row exists for the idempotency key."""
        ...

    async def auto_approved_total(self, buyer_id: str, since: datetime) -> list[Money]: ...
    async def record_claim_evidence(self, claim_id: str, uris: Sequence[str]) -> None: ...
    async def claim_evidence_count(self, claim_id: str) -> int: ...


def _now() -> datetime:
    return datetime.now(UTC)


AUTO_APPROVE = "auto_approve"


def _counts_as_auto(entry: AuditEntry, buyer_id: str, since: datetime) -> bool:
    return (
        entry.acting_buyer_id == buyer_id
        and entry.at >= since
        and entry.outcome == "ok"
        and entry.decision == AUTO_APPROVE
        and entry.amount_minor is not None
        and entry.currency is not None
    )


def _reserves(record: IdemRecord, buyer_id: str, since: datetime) -> bool:
    return (
        record.buyer_id == buyer_id
        and record.decision == AUTO_APPROVE
        and record.amount is not None
        and record.created_at >= since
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
        self._fail_audit: Exception | None = None

    def fail_audit_next(self, exc: Exception) -> None:
        """Test hook: the next audit insert (`append_audit` or the audit part of
        `complete_write`) raises `exc`, once; `complete_write` then leaves the row pending."""
        self._fail_audit = exc

    def _audit_insert_check(self) -> None:
        if self._fail_audit is not None:
            exc, self._fail_audit = self._fail_audit, None
            raise exc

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
        buyer_id: str | None = None,
        amount: Money | None = None,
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
            buyer_id=buyer_id,
            amount=amount,
        )
        if jti is not None:
            self._jtis[jti] = (apr_id, key)

    async def complete_write(
        self, key: str, result: dict[str, Any], *, audit: AuditEntry | None = None
    ) -> None:
        record = self._idem[key]
        if audit is not None:
            self._audit_insert_check()  # raises before anything changed: the row stays pending
            self.audit.append(audit)
        self._idem[key] = replace(record, status="completed", result=dict(result))

    async def is_jti_used(self, jti: str) -> bool:
        return jti in self._jtis

    async def append_audit(self, entry: AuditEntry) -> None:
        self._audit_insert_check()
        self.audit.append(entry)

    async def has_audit(self, key: str) -> bool:
        return any(e.idempotency_key == key for e in self.audit)

    async def auto_approved_total(self, buyer_id: str, since: datetime) -> list[Money]:
        reserved = {
            r.key: r.amount
            for r in self._idem.values()
            if _reserves(r, buyer_id, since) and r.amount is not None
        }
        audited: dict[str, Money] = {}
        for e in self.audit:
            if (
                _counts_as_auto(e, buyer_id, since)
                and e.idempotency_key not in reserved
                and e.amount_minor is not None
                and e.currency is not None
            ):
                audited.setdefault(
                    e.idempotency_key, Money(amount_minor=e.amount_minor, currency=e.currency)
                )
        return [*reserved.values(), *audited.values()]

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
            buyer_id=row.buyer_id,
            amount=(
                None
                if row.amount_minor is None or row.currency is None
                else Money(amount_minor=int(row.amount_minor), currency=row.currency)
            ),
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
        buyer_id: str | None = None,
        amount: Money | None = None,
    ) -> None:
        now = _now()
        money = {
            "buyer_id": buyer_id,
            "amount_minor": None if amount is None else amount.amount_minor,
            "currency": None if amount is None else amount.currency,
        }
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
                        **money,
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
                        .values(created_at=now, decision=decision, **money)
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

    async def complete_write(
        self, key: str, result: dict[str, Any], *, audit: AuditEntry | None = None
    ) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                update(idempotency_keys)
                .where(idempotency_keys.c.key == key)
                .values(status="completed", result=result, completed_at=_now())
            )
            if audit is not None:
                await conn.execute(write_audit.insert().values(**_audit_row(audit)))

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
            await conn.execute(write_audit.insert().values(**_audit_row(entry)))

    async def has_audit(self, key: str) -> bool:
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    select(write_audit.c.id).where(write_audit.c.idempotency_key == key).limit(1)
                )
            ).first()
        return row is not None

    async def auto_approved_total(self, buyer_id: str, since: datetime) -> list[Money]:
        k, a = idempotency_keys.c, write_audit.c
        reserved = and_(
            k.buyer_id == buyer_id,
            k.decision == AUTO_APPROVE,
            k.created_at >= since,
            k.amount_minor.is_not(None),
            k.currency.is_not(None),
        )
        rows_part = select(k.amount_minor, k.currency).where(reserved)
        # audit rows of keys that have no reserving row, once per key
        audit_part = (
            select(a.amount_minor, a.currency)
            .distinct(a.idempotency_key)
            .where(
                a.acting_buyer_id == buyer_id,
                a.at >= since,
                a.outcome == "ok",
                a.decision == AUTO_APPROVE,
                a.amount_minor.is_not(None),
                a.currency.is_not(None),
                ~exists().where(and_(k.key == a.idempotency_key, reserved)),
            )
            .order_by(a.idempotency_key, a.id)
        )
        query = union_all(rows_part, audit_part.subquery().select())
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


def _audit_row(entry: AuditEntry) -> dict[str, Any]:
    return {
        "at": entry.at,
        "tool": entry.tool,
        "tier": entry.tier,
        "acting_buyer_id": entry.acting_buyer_id,
        "ticket_id": entry.ticket_id,
        "idempotency_key": entry.idempotency_key,
        "entity_type": entry.entity_type,
        "entity_id": entry.entity_id,
        "outcome": entry.outcome,
        "error_type": entry.error_type,
        "decision": entry.decision,
        "policy_id": entry.policy_id,
        "policy_version": entry.policy_version,
        "rule_ids": list(entry.rule_ids),
        "approvers": list(entry.approvers),
        "jti": entry.jti,
        "apr_id": entry.apr_id,
        "amount_minor": entry.amount_minor,
        "currency": entry.currency,
        "recovered": entry.recovered,
    }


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
