"""Exactly-once node effects (M5.1b; plan §4.1, §10 `graph_node_effects`).

A node that writes does so in ONE short transaction opened by `node_effect`: the ticket's lease
row is locked (`SELECT ... FOR UPDATE`) and checked (holder, fence, not expired) inside that
transaction, the node's rows are written, and the node's state update is recorded in
`app.graph_node_effects` under (message_id, node, seq) before the commit. If the lease no longer
holds, everything is rolled back and `LeaseLost` is raised: the run writes nothing (owner ruling
B, 2026-12-18: "Every node-effect transaction verifies that the lease is still held by this run
(holder and a fencing counter) and aborts without writing if not").

A node replayed after a crash (its effect committed, its checkpoint not) finds the recorded
update (`stored_effect`, read BEFORE any model or tool call) and returns it without writing or
calling anything again. No transaction is open while a node waits for a model or a tool (M5.1
note, M3 gate round 1: "do not hold row locks across model or tool calls once live models run").
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from agent.runs.lease import Lease, LeaseLost, SessionFactory, holds, locked_row
from common.tickets.models import GraphNodeEffect

Clock = Callable[[], datetime]


async def stored_effect(
    session_factory: SessionFactory, lease: Lease, *, node: str, seq: int = 0
) -> dict[str, Any] | None:
    """The update recorded for (lease.message_id, node, seq), or None (short read)."""
    async with session_factory() as session:
        row = await session.get(GraphNodeEffect, (lease.message_id, node, seq))
        update = None if row is None else dict(row.update)
        await session.rollback()
    return update


async def _check(session: AsyncSession, lease: Lease, *, now: datetime) -> None:
    if not holds(await locked_row(session, lease.ticket_id), lease, now=now):
        raise LeaseLost(f"lease of ticket {lease.ticket_id} lost (fence {lease.fence})")


@asynccontextmanager
async def fenced_transaction(
    session_factory: SessionFactory, lease: Lease, *, clock: Clock
) -> AsyncGenerator[AsyncSession]:
    """One short transaction that commits only while `lease` holds.

    The lease row is locked and checked on entry (`LeaseLost` before the body runs) and its
    expiry is checked again before the commit (holder and fence cannot change meanwhile: the row
    is locked). On `LeaseLost` or any error nothing is written.
    """
    async with session_factory() as session:
        try:
            await _check(session, lease, now=clock())
            yield session
            await _check(session, lease, now=clock())
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


@dataclass
class NodeEffect:
    """`stored`: the update recorded earlier (the body must then write nothing); `session`: the
    open transaction; `update`: the node's state update, set by the body (JSON only)."""

    stored: dict[str, Any] | None
    session: AsyncSession
    update: dict[str, Any] | None = None


@asynccontextmanager
async def node_effect(
    session_factory: SessionFactory,
    lease: Lease,
    *,
    node: str,
    seq: int = 0,
    clock: Clock,
) -> AsyncGenerator[NodeEffect]:
    """The fenced transaction of one node effect (see the module docstring).

    On exit: an effect stored earlier → rollback (nothing new is written); otherwise the effect
    row is inserted with `eff.update` and everything commits together, if the lease still holds.
    """
    async with session_factory() as session:
        try:
            await _check(session, lease, now=clock())
            row = await session.get(GraphNodeEffect, (lease.message_id, node, seq))
            eff = NodeEffect(stored=None if row is None else dict(row.update), session=session)
            yield eff
            if eff.stored is not None:
                await session.rollback()
                return
            if eff.update is None:
                raise RuntimeError(f"node {node!r} recorded no update")
            session.add(
                GraphNodeEffect(message_id=lease.message_id, node=node, seq=seq, update=eff.update)
            )
            await _check(session, lease, now=clock())
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


__all__ = ["NodeEffect", "fenced_transaction", "node_effect", "stored_effect"]
