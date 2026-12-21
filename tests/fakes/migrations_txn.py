"""Run a migration's `downgrade()` / `upgrade()` INSIDE a transaction that the test rolls back.

Owner rule 2026-12-21: no test changes or deletes rows of the dev database, and a downgrade does
(0010 and 0011 discard their notification kinds' rows; 0006 drops tables). `alembic downgrade`
against the dev database is therefore not run by any test. PostgreSQL DDL is transactional: the
revision modules' own `downgrade()` functions are called through alembic operations bound to the
connection of `fakes.m54a_pg.rolled_back`, and the transaction is rolled back at the end, so the
dev database is never altered. (A scratch database cannot be created: the dev role has no
CREATEDB.)
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy.ext.asyncio import AsyncConnection

VERSIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def revisions() -> dict[str, ModuleType]:
    """Every revision module by its revision id."""
    found: dict[str, ModuleType] = {}
    for path in sorted(VERSIONS.glob("*.py")):
        spec = importlib.util.spec_from_file_location(f"_rev_{path.stem}", path)
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        found[str(module.revision)] = module
    return found


def head() -> str:
    mods = revisions()
    parents = {str(m.down_revision) for m in mods.values()}
    (only,) = [r for r in mods if r not in parents]
    return only


def chain_down(to: str) -> list[ModuleType]:
    """The modules to downgrade, newest first, to leave the database at revision `to`."""
    mods = revisions()
    out: list[ModuleType] = []
    current = head()
    while current != to:
        module = mods[current]
        out.append(module)
        current = str(module.down_revision)
    return out


def _run(sync_conn: Any, module: ModuleType, direction: str) -> None:
    with Operations.context(MigrationContext.configure(sync_conn)):
        getattr(module, direction)()


async def downgrade_to(conn: AsyncConnection, to: str) -> None:
    for module in chain_down(to):
        await conn.run_sync(_run, module, "downgrade")


async def run_revision(conn: AsyncConnection, revision: str, direction: str) -> None:
    await conn.run_sync(_run, revisions()[revision], direction)


__all__ = ["chain_down", "downgrade_to", "head", "revisions", "run_revision"]
