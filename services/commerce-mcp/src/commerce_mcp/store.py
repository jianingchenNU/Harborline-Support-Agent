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

Round 2: a row the ERP refused definitively is "failed" (`fail_write`; reserves nothing and is
re-armable with the same payload); `complete_write` completes only a pending row (and audits only
then); `PgMcpStore` takes the entity locks of a task on one connection of a separate lock engine
with a bounded, backed-off wait (`Conflict` "busy", retryable); `check_runtime_role` refuses the
schema owner at startup.

`InMemoryMcpStore` serves tests and `ERP_ADAPTER=fake` dev runs; `PgMcpStore` is production
(runtime role `mcp_app`: SELECT/INSERT/UPDATE on idempotency_keys, SELECT/INSERT on the other
tables; the schema owner `mcp` only runs migrations, plan §9/§10).
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from sqlalchemy import and_, exists, func, or_, select, text, union_all, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool, PoolProxiedConnection

from commerce_mcp.db import (
    MCP_SCHEMA,
    approval_token_uses,
    claim_evidence,
    idempotency_keys,
    write_audit,
)
from commerce_mcp.errors import CODE_BUSY
from common.errors import Conflict
from common.money import Money

# Entity locks (round 2 R4): how long a write waits for a lock before a retryable Conflict
# ("busy"), the backoff between attempts, and how many lock connections may be open at once.
LOCK_WAIT_SECONDS = 10.0
LOCK_BACKOFF_START = 0.01
LOCK_BACKOFF_MAX = 0.25
LOCK_CONNECTIONS = 16
# Round 3 finding 1: the asyncpg connect timeout of the lock engine (seconds), so a stalled
# Postgres cannot hold a connect past the wait bound; never more than this.
LOCK_CONNECT_TIMEOUT_MAX = 10.0
# Lock invariant (owner, after the delta gate): no await on a lock connection is unbounded.
# Waiting for locks (slot, connect, try-lock, commit, the close between retries, nested attempts)
# shares ONE deadline of `lock_wait` per write; when it expires the raw connection is terminated
# and "busy" is raised within `lock_wait` plus this margin in OUR code (scheduling and the
# synchronous terminate; the fake-connection tests measure it; contracts/mcp-tools.md states it).
# On a real Postgres stall during try-lock, commit or a nested lock the driver adds up to
# LOCK_DRIVER_GRACE on top (see there).
LOCK_GIVE_UP_MARGIN = 0.5
# Releasing a lock after the write (unlock + commit, and the close of the outermost lock) has its
# own bound; on expiry the connection is terminated (ending the session releases its advisory
# locks once the server notices the closed socket) and the write's result still stands. A stalled
# unlock on a real Postgres returns up to LOCK_DRIVER_GRACE after this bound.
LOCK_RELEASE_TIMEOUT = 2.0
# Documentation only, bounds nothing (owner, 2026-12-16): SQLAlchemy's asyncpg adapter handles the
# cancellation of a stalled statement (try-lock, commit, nested lock, unlock) as an exit: it
# invalidates the connection, whose terminate first awaits a shielded graceful close with this
# timeout (seconds) before our terminate runs. Measured once with a TCP proxy in front of Postgres
# ("busy" about lock_wait + 2 s; stalled unlock about LOCK_RELEASE_TIMEOUT + 2 s); not asserted by
# an automated test. M9.5 runs the lock statements on the raw asyncpg driver so the bound is exact.
LOCK_DRIVER_GRACE = 2.0

# "failed": the ERP refused the write definitively (round 2 R6); retryable with the same key
# and payload (re-armed by begin_write(rearm_failed=True)); it reserves nothing.
IdemStatus = Literal["pending", "completed", "failed"]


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
    reason_code: str | None = None  # the request's reason_code (round 2 R2)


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
        rearm_failed: bool = False,
        now: datetime | None = None,
    ) -> None:
        """One transaction: the pending idempotency row and (if `jti`) the token use.
        `now` stamps `created_at` (the server's clock, the same one `rearm_pending_before` and
        the pending window are measured on); the store's wall clock when None.

        Raises `IdempotencyKeyExists` if the key exists, unless it is a row with the same
        payload hash that is known not to have reached the ERP: a pending row created before
        `rearm_pending_before`, or (with `rearm_failed`) a failed row; it is re-armed.
        Raises `JtiAlreadyUsed` if the jti is spent. Either error leaves nothing behind."""
        ...

    async def complete_write(
        self, key: str, result: dict[str, Any], *, audit: AuditEntry | None = None
    ) -> None:
        """Mark a PENDING row completed with `result` and (if given) insert `audit`, in ONE
        transaction: if the audit insert fails, the row stays pending. A row that is not
        pending (already completed by a concurrent recovery) is left as it is and nothing is
        audited (round 2 R7)."""
        ...

    async def fail_write(self, key: str) -> None:
        """Mark a PENDING row failed: the ERP refused the write definitively (round 2 R6)."""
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
        record.status != "failed"
        and record.buyer_id == buyer_id
        and record.decision == AUTO_APPROVE
        and record.amount is not None
        and record.created_at >= since
    )


# --- in memory -----------------------------------------------------------------------------
class InMemoryMcpStore:
    """Same semantics as `PgMcpStore`, in process (one event loop)."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock: Callable[[], datetime] = clock or _now  # the service clock (asgi)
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
        rearm_failed: bool = False,
        now: datetime | None = None,
    ) -> None:
        # No await between the checks and the inserts: atomic within the event loop.
        stamp = now if now is not None else self._clock()
        existing = self._idem.get(key)
        if existing is not None and not _rearmable(
            existing, payload_hash, rearm_pending_before, rearm_failed=rearm_failed
        ):
            raise IdempotencyKeyExists(key)
        if jti is not None and jti in self._jtis:
            raise JtiAlreadyUsed(jti)
        self._idem[key] = IdemRecord(
            key=key,
            tool=tool,
            payload_hash=payload_hash,
            status="pending",
            result=None,
            created_at=stamp,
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
        if record.status != "pending":
            return  # completed by a concurrent recovery: no second result, no second audit
        if audit is not None:
            self._audit_insert_check()  # raises before anything changed: the row stays pending
            self.audit.append(audit)
        self._idem[key] = replace(record, status="completed", result=dict(result))

    async def fail_write(self, key: str) -> None:
        record = self._idem.get(key)
        if record is not None and record.status == "pending":
            self._idem[key] = replace(record, status="failed", result=None)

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


def _rearmable(
    record: IdemRecord, payload_hash: str, before: datetime | None, *, rearm_failed: bool
) -> bool:
    if record.payload_hash != payload_hash:
        return False
    if rearm_failed and record.status == "failed":
        return True
    return before is not None and record.status == "pending" and record.created_at < before


# --- Postgres ------------------------------------------------------------------------------
class PgMcpStore:
    """Schema `mcp` over an async SQLAlchemy engine (asyncpg).

    Entity locks (round 2 R4) are session-level advisory locks taken on a connection of their
    own engine (`lock_engine`; by default one without a pool, bounded by `LOCK_CONNECTIONS`), so
    lock holders and waiters never take connections from the pool that `begin_write` and
    `complete_write` need. The locks of one task (buyer → order) share ONE connection. A lock is
    taken with `pg_try_advisory_lock` and retried with backoff for at most `lock_wait` seconds;
    then the write fails with a retryable `Conflict` ("busy"). `lock_wait` is ONE budget per
    write: the deadline lives on the lock session and nested locks get what is left.

    Lock invariant: no await on a lock connection is unbounded. Waiting (slot, connect,
    try-lock, commit, the close between retries, nested attempts) runs under the remaining
    budget; releasing (unlock, commit, final close) under `LOCK_RELEASE_TIMEOUT`. When a bound
    expires the raw asyncpg connection is terminated (`Connection.terminate()` closes the socket;
    the server ends the session, and with it its advisory locks, once it notices the closed
    socket — during a network partition that depends on its TCP keepalive settings), the pool
    proxy is detached so nothing tries SQLAlchemy's graceful close later, and the slot is
    released. Our code gives up within `LOCK_GIVE_UP_MARGIN` of the bound; when a statement
    (try-lock, commit, nested lock, unlock) stalls on a real Postgres, SQLAlchemy's cancellation
    handling first awaits its own graceful close, up to `LOCK_DRIVER_GRACE` more (measured). The
    close between retries and the final close hold their bounds."""

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        lock_engine: AsyncEngine | None = None,
        lock_wait: float = LOCK_WAIT_SECONDS,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._engine = engine
        self._clock: Callable[[], datetime] = clock or _now  # the service clock (asgi)
        self._own_lock_engine = lock_engine is None
        self._lock_engine = lock_engine or create_async_engine(
            engine.url,
            poolclass=NullPool,
            connect_args={
                "server_settings": {"timezone": "UTC"},
                "timeout": min(max(lock_wait, 0.1), LOCK_CONNECT_TIMEOUT_MAX),
            },
        )
        self._lock_wait = lock_wait
        self._lock_slots = asyncio.Semaphore(LOCK_CONNECTIONS)
        # the lock connection this task holds (nested entity_lock calls reuse it)
        self._held: ContextVar[_LockSession | None] = ContextVar(
            f"mcp_lock_session_{id(self)}", default=None
        )

    async def aclose(self) -> None:
        """Dispose the lock engine this store created (the main engine is the caller's)."""
        if self._own_lock_engine:
            await self._lock_engine.dispose()

    async def check_runtime_role(self) -> None:
        """Refuse to serve as the owner of schema `mcp` (or a role with its privileges, e.g. a
        superuser): the runtime role `mcp_app` must not be able to rewrite the audit (R10)."""
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT current_user AS who, n.nspowner::regrole::text AS owner, "
                        "pg_has_role(current_user, n.nspowner, 'USAGE') AS owns "
                        "FROM pg_namespace n WHERE n.nspname = :schema"
                    ),
                    {"schema": MCP_SCHEMA},
                )
            ).first()
        if row is None:
            raise RuntimeError(
                "schema mcp does not exist: run make up and make migrate before commerce-mcp"
            )
        if row.owns:
            raise RuntimeError(
                f"MCP_DATABASE_URL connects as {row.who}, which owns schema mcp (owner "
                f"{row.owner}); commerce-mcp must run as the runtime role mcp_app "
                "(the owner URL is MCP_MIGRATE_DATABASE_URL, for migrations only)"
            )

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
        """Session-level advisory lock, held across the ERP call (the jti/pending commit
        happens inside it, so a transaction-level lock would end too early). The outermost lock
        of a task opens the lock connection; nested locks reuse it (one connection per write).
        All locks of a write wait at most `lock_wait` seconds in total, then raise
        Conflict(retryable=True, "busy") (up to `LOCK_DRIVER_GRACE` later when a statement stalls
        on a real Postgres). Releasing never raises: the body's outcome stands."""
        params = {"t": f"mcp:{entity_type}", "i": entity_id}
        held = self._held.get()
        if held is not None:
            await self._acquire_on(held, params, entity_type, entity_id)
            try:
                yield
            finally:
                await _release(held, params, close=False)
            return
        deadline = asyncio.get_running_loop().time() + self._lock_wait
        session = await self._open_locked(params, deadline, entity_type, entity_id)
        reset = self._held.set(session)
        try:
            yield
        finally:
            self._held.reset(reset)
            await _release(session, params, close=True)

    async def _try_lock(self, conn: AsyncConnection, params: dict[str, str]) -> bool:
        got = (
            await conn.execute(
                text("SELECT pg_try_advisory_lock(hashtext(:t), hashtext(:i))"), params
            )
        ).scalar_one()
        await conn.commit()
        return bool(got)

    async def _acquire_on(
        self,
        session: _LockSession,
        params: dict[str, str],
        entity_type: str,
        entity_id: str,
    ) -> None:
        """A nested lock on the connection this task already holds (its outer locks stay),
        within what is left of the write's budget. A session marked broken is busy at once (no
        statement); an attempt that does not answer in time terminates the session (its outer
        locks end with it, once the server notices) and is busy (on a real stall up to
        `LOCK_DRIVER_GRACE` after the deadline: SQLAlchemy's graceful close runs first)."""
        loop = asyncio.get_running_loop()
        delay = LOCK_BACKOFF_START
        while True:
            if session.broken or session.closed:
                raise _busy(entity_type, entity_id)
            remaining = session.deadline - loop.time()
            if remaining <= 0:
                raise _busy(entity_type, entity_id)
            try:
                async with asyncio.timeout(remaining):
                    got = await self._try_lock(session.conn, params)
            except BaseException as exc:
                session.terminate()
                if isinstance(exc, TimeoutError):
                    raise _busy(entity_type, entity_id) from None
                raise
            if got:
                return
            delay = await _backoff(delay, session.deadline, entity_type, entity_id)

    async def _open_locked(
        self, params: dict[str, str], deadline: float, entity_type: str, entity_id: str
    ) -> _LockSession:
        """Open a lock connection holding the lock. Between attempts the connection and its
        slot are given back, so waiters hold nothing. Every await of an attempt (slot, connect,
        try-lock, commit) and the close between attempts runs under the remaining wait: when it
        expires the connection is terminated, the slot released, and the write is busy (a stalled
        try-lock or commit on a real Postgres adds up to `LOCK_DRIVER_GRACE`: SQLAlchemy's
        cancellation handling does a graceful close before our terminate)."""
        loop = asyncio.get_running_loop()
        delay = LOCK_BACKOFF_START
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise _busy(entity_type, entity_id)
            acquired = False
            session: _LockSession | None = None
            try:
                async with asyncio.timeout(remaining):
                    await self._lock_slots.acquire()
                    acquired = True
                    conn = await self._lock_engine.connect()
                    session = _LockSession(conn, self._lock_slots, deadline)
                    # no I/O on an open connection (a plain attribute read in a greenlet); kept
                    # so that giving up can terminate the driver connection synchronously
                    session.raw = await conn.get_raw_connection()
                    got = await self._try_lock(conn, params)
            except BaseException as exc:
                if session is not None:
                    session.terminate()
                elif acquired:
                    self._lock_slots.release()
                if isinstance(exc, TimeoutError):
                    raise _busy(entity_type, entity_id) from None
                raise
            if got:
                return session
            # the close between attempts is bounded by what is left of the wait; a close that
            # does not finish terminates the connection (the loop then gives up when time's up)
            await session.close(deadline - loop.time())
            delay = await _backoff(delay, deadline, entity_type, entity_id)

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
        rearm_failed: bool = False,
        now: datetime | None = None,
    ) -> None:
        now = now if now is not None else self._clock()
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
                k = idempotency_keys.c
                rearmable: list[Any] = []
                if rearm_pending_before is not None:
                    rearmable.append(
                        and_(k.status == "pending", k.created_at < rearm_pending_before)
                    )
                if rearm_failed:
                    rearmable.append(k.status == "failed")
                if not rearmable:
                    raise IdempotencyKeyExists(key)
                rearmed = (
                    await conn.execute(
                        update(idempotency_keys)
                        .where(and_(k.key == key, k.payload_hash == payload_hash, or_(*rearmable)))
                        .values(
                            status="pending",
                            result=None,
                            completed_at=None,
                            created_at=now,
                            decision=decision,
                            **money,
                        )
                        .returning(k.key)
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
            # Only a pending row completes; a concurrent completion waits on the row lock and
            # then sees it completed (READ COMMITTED re-checks the WHERE): no second audit (R7).
            done = (
                await conn.execute(
                    update(idempotency_keys)
                    .where(idempotency_keys.c.key == key, idempotency_keys.c.status == "pending")
                    .values(status="completed", result=result, completed_at=self._clock())
                    .returning(idempotency_keys.c.key)
                )
            ).first()
            if done is not None and audit is not None:
                await conn.execute(write_audit.insert().values(**_audit_row(audit)))

    async def fail_write(self, key: str) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                update(idempotency_keys)
                .where(idempotency_keys.c.key == key, idempotency_keys.c.status == "pending")
                .values(status="failed", result=None)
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
            k.status != "failed",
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
        now = self._clock()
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
        "reason_code": entry.reason_code,
    }


@dataclass(slots=True)
class _LockSession:
    """A lock connection, the slot it occupies and the write's lock deadline (ONE budget for
    all locks of a write); ending the session (close or terminate) ends any lock still held."""

    conn: AsyncConnection
    slots: asyncio.Semaphore
    deadline: float
    # the pool proxy of the connection (`AsyncConnection.get_raw_connection()`), read once at
    # open time so that `terminate()` never awaits
    raw: PoolProxiedConnection | None = None
    closed: bool = False
    # the connection is unusable (a statement was abandoned or it was terminated): nested lock
    # attempts are busy at once
    broken: bool = False

    def terminate(self) -> None:
        """Give up on the connection synchronously: asyncpg `Connection.terminate()` closes the
        socket without a round trip of its own (the server ends the session, and with it every
        advisory lock on it, once it notices the closed socket; during a network partition that
        depends on its TCP keepalive settings); the pool proxy is then detached, so neither the
        pool nor garbage collection attempts SQLAlchemy's graceful close later. This does not undo
        a graceful close SQLAlchemy already started while handling the cancellation of a stalled
        statement (up to `LOCK_DRIVER_GRACE`, before this runs). The slot is released. Never
        raises, never awaits."""
        if self.closed:
            return
        self.closed = True
        self.broken = True
        try:
            if self.raw is not None:
                driver = self.raw.driver_connection
                if driver is not None:
                    with suppress(Exception):
                        driver.terminate()
                with suppress(Exception):
                    self.raw.detach()
        finally:
            self.slots.release()

    async def close(self, within: float) -> None:
        """Close within `within` seconds; on expiry or error terminate instead. Cancellation
        terminates and propagates."""
        if self.closed:
            return
        try:
            async with asyncio.timeout(max(within, 0.0)):
                await self.conn.close()
        except BaseException as exc:
            self.terminate()
            if not isinstance(exc, Exception):
                raise
            return
        self.closed = True
        self.slots.release()


async def _release(session: _LockSession, params: dict[str, str], *, close: bool) -> None:
    """Release one lock after the body: unlock + commit (and, for the outermost lock, close the
    connection) within `LOCK_RELEASE_TIMEOUT` together. On expiry or error the session is
    terminated (ending it releases its advisory locks once the server notices) and the slot
    released; no Exception is raised, so the body's result or error stands. A stalled unlock on a
    real Postgres returns up to `LOCK_DRIVER_GRACE` after `LOCK_RELEASE_TIMEOUT` (SQLAlchemy's
    graceful close runs first); the final close holds its bound. Cancellation terminates and
    propagates."""
    if session.closed:
        return
    if session.broken:
        session.terminate()
        return
    try:
        async with asyncio.timeout(LOCK_RELEASE_TIMEOUT):
            await _unlock(session.conn, params)
            if close:
                await session.conn.close()
    except BaseException as exc:
        session.terminate()
        if not isinstance(exc, Exception):
            raise
        return
    if close:
        session.closed = True
        session.slots.release()


def _busy(entity_type: str, entity_id: str) -> Conflict:
    return Conflict(
        "busy: another write of this entity is running; retry shortly",
        retryable=True,
        details={"entity_type": entity_type, "entity_id": entity_id, "code": CODE_BUSY},
    )


async def _backoff(delay: float, deadline: float, entity_type: str, entity_id: str) -> float:
    """Sleep `delay` (with jitter) unless that passes the deadline; return the next delay."""
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining <= 0:
        raise _busy(entity_type, entity_id)
    await asyncio.sleep(min(remaining, delay * (0.5 + random.random())))  # noqa: S311
    return min(delay * 2, LOCK_BACKOFF_MAX)


async def _unlock(conn: AsyncConnection, params: dict[str, str]) -> None:
    """Unlock on the lock connection; the caller bounds it and terminates the session when it
    fails (ending the session ends the lock)."""
    await conn.execute(text("SELECT pg_advisory_unlock(hashtext(:t), hashtext(:i))"), params)
    await conn.commit()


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
