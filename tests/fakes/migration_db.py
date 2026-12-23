"""The database on which migration round trips run: `hl_t_<worktree>_m<worker>`.

A test that downgrades a migration deletes real rows (0008 deletes every outbound reply and drops
`reply_drafts`; 0006 drops approvals, decisions, users and pat_audit; 0010 and 0011 delete their
notification kinds). It therefore NEVER runs on the dev database, nor on the database the other
tests of its worker use. `scripts/test_db.py` creates one such database per pytest worker, a clone
of the test template at head (M7.0; until then every run shared `harborline_migrations_test`).

`migration_db` (a fixture of `tests/integration/conftest`-style files: import it) derives the URL
from the test settings' DATABASE_URL by replacing ONLY the database name, holds a PostgreSQL
advisory lock for the whole test (nothing else uses the database meanwhile), and FAILS (no skip)
unless `select current_database()` is exactly that database; a missing one fails too. Alembic runs
against it with DATABASE_URL set in the child's environment.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest
from sqlalchemy.engine import make_url

from fakes import db_isolation, deployed
from fakes.m54a_pg import REPO, settings

DATABASE = os.environ[db_isolation.ENV_MIGRATION]  # set by tests/conftest.py, no default
LOCK_KEY = 6_100_065  # one advisory lock key for every migration round trip


@dataclass(frozen=True)
class MigrationDb:
    url: str = field(repr=False)  # as DATABASE_URL (the app's driver); holds the password
    dsn: str = field(repr=False)  # libpq form for psycopg; holds the password

    def alembic(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "DATABASE_URL": self.url}
        return subprocess.run(  # noqa: S603
            ["uv", "run", "--frozen", "alembic", *args],  # noqa: S607
            cwd=REPO, env=env, capture_output=True, text=True, timeout=300, check=False,
        )  # fmt: skip

    def connect(self) -> psycopg.Connection[Any]:
        return psycopg.connect(self.dsn, autocommit=True)

    def scalar(self, sql: str, **params: Any) -> Any:
        with self.connect() as c:
            row = c.execute(sql, params or None).fetchone()  # type: ignore[call-overload]
        return None if row is None else row[0]


def url_of(dev_url: str) -> tuple[str, str]:
    """(DATABASE_URL, libpq DSN) of the migration database: only the database name changes."""
    parsed = make_url(dev_url).set(database=DATABASE)
    sync = parsed.set(drivername="postgresql")
    return parsed.render_as_string(hide_password=False), sync.render_as_string(hide_password=False)


def acquire() -> tuple[MigrationDb, psycopg.Connection[Any]]:
    """Connect (fail if missing), verify the database name, take the advisory lock. The caller
    closes the returned connection to release the lock."""
    dev = deployed.checked_url(settings().database_url, "owner", "DATABASE_URL")
    url, dsn = url_of(dev)
    try:
        lock = psycopg.connect(dsn, autocommit=True)
    except psycopg.OperationalError as err:
        pytest.fail(
            f"the database {DATABASE} is not reachable: run make test-only ({type(err).__name__})"
        )
    name = lock.execute("select current_database()").fetchone()
    if name != (DATABASE,):
        lock.close()
        pytest.fail(f"refusing to run migrations on {name}")
    lock.execute("select pg_advisory_lock(%s)", (LOCK_KEY,))
    return MigrationDb(url=url, dsn=dsn), lock


_AT_HEAD: list[bool] = []


def at_head(db: MigrationDb) -> None:
    """`alembic upgrade head` on the migration database, once per process (every round trip puts
    it back at head before it releases the lock)."""
    if not _AT_HEAD:
        done = db.alembic("upgrade", "head")
        assert done.returncode == 0, done.stdout + done.stderr
        _AT_HEAD.append(True)


def worker_url() -> str:
    """The worker role's URL (asyncpg) on the migration database."""
    secret = settings().checkpoint_database_url
    assert secret is not None
    raw = deployed.checked_url(secret, "worker", "CHECKPOINT_DATABASE_URL")
    parsed = make_url(raw).set(database=DATABASE, drivername="postgresql+asyncpg")
    return parsed.render_as_string(hide_password=False)


@pytest.fixture
def migration_db() -> Iterator[MigrationDb]:
    db, lock = acquire()
    try:
        yield db
    finally:
        lock.close()  # releases the session lock


__all__ = [
    "DATABASE",
    "LOCK_KEY",
    "MigrationDb",
    "acquire",
    "at_head",
    "migration_db",
    "url_of",
    "worker_url",
]
