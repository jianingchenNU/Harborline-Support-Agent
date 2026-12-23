"""Which database this pytest process runs on (M7.0): never the dev database.

`configure()` runs when tests/conftest.py is imported, before anything is collected. In a run
started by `python -m scripts.test_db pytest` (make test, make check, make test-only) it points the
six database settings at the clone of this worker, `<family>_w<i>`, asks each role `select
current_database()`, and stops the run on any other answer. The settings must already name a
database of the family: nothing here reads .env, so there is no way back to the dev database.

A plain `pytest` has no databases: the settings then name an address nothing listens on, so a
test that needs a database fails and every other test runs.

In both cases asyncpg and psycopg refuse, in this process, any database but the worker's own two
(`guard`): code that finds the dev connection string by another way (a test that clears the
environment and reads .env) fails too, also when it swallows the refusal (`refusals`, checked
after each test by an autouse fixture). Child processes inherit the settings.
"""

from __future__ import annotations

import os
import re
from typing import Any

import asyncpg.connect_utils
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import make_url

ENV_FAMILY = "HARBORLINE_TEST_DB"
ENV_MIGRATION = "HARBORLINE_TEST_MIGRATION_DB"
ROLES = {
    "DATABASE_URL": "app",
    "API_DATABASE_URL": "app_api",
    "MCP_DATABASE_URL": "mcp_app",
    "MCP_MIGRATE_DATABASE_URL": "mcp",
    "CHECKPOINT_DATABASE_URL": "app_worker",
    "LOGISTICS_DATABASE_URL": "logistics",
}
DEAD_PORT = 1  # nothing listens there; some tests use it for an unreachable database
NO_DATABASE = "no_database_use_make_test_only"

refusals: list[str] = []
_allowed: set[str] = set()


class RefusedDatabase(RuntimeError):
    """A test tried to reach a database that is not its worker's own."""


def worker_index(environ: dict[str, str] | os._Environ[str]) -> int:
    match = re.fullmatch(r"gw(\d+)", environ.get("PYTEST_XDIST_WORKER", "gw0"))
    if match is None:
        pytest.exit("db_isolation: unknown pytest worker name", returncode=4)
    return int(match[1])


def worker_urls(environ: dict[str, str] | os._Environ[str], family: str) -> dict[str, str]:
    """The six settings on this worker's clone; ValueError when a setting is missing or names a
    database outside the family (the message never quotes a connection string)."""
    if not re.fullmatch(r"hl_t_[0-9a-f]{8}", family):
        raise ValueError(f"{ENV_FAMILY} is not a test database family")
    out: dict[str, str] = {}
    for key, role in ROLES.items():
        if key not in environ:
            raise ValueError(f"{key} is not set")
        url = make_url(environ[key])
        if not re.fullmatch(rf"{family}_w\d{{1,2}}", url.database or ""):
            raise ValueError(f"{key} names the database {url.database!r}, not one of {family}")
        if url.username != role:
            raise ValueError(f"{key} has the role {url.username!r}, not {role!r}")
        name = f"{family}_w{worker_index(environ)}"
        out[key] = url.set(database=name).render_as_string(hide_password=False)
    return out


def verify(urls: dict[str, str], database: str) -> None:
    """Every role reaches `database` and nothing else."""
    for key, url in urls.items():
        dsn = make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)
        try:
            with psycopg.connect(dsn, connect_timeout=20) as conn:
                row = conn.execute("select current_database(), current_user").fetchone()
        except psycopg.Error as err:
            raise ValueError(f"{key}: no connection to {database} ({type(err).__name__})") from None
        if row != (database, ROLES[key]):
            raise ValueError(f"{key} reaches {row}, not {database} as {ROLES[key]}")


def check_target(database: str | None, port: object) -> None:
    if database in _allowed or str(port) == str(DEAD_PORT):
        return
    refusals.append(str(database))
    raise RefusedDatabase(f"a test may not connect to the database {database!r} (db_isolation)")


def guard() -> None:
    """asyncpg and psycopg refuse every database outside `_allowed`, before they connect."""
    if getattr(asyncpg.connect_utils._connect_addr, "_isolated", False):  # pyright: ignore
        return
    connect_addr: Any = asyncpg.connect_utils._connect_addr  # pyright: ignore

    async def _connect_addr(*, addr: Any, params: Any, **kwargs: Any) -> Any:
        check_target(params.database, addr[1] if isinstance(addr, tuple) else None)
        return await connect_addr(addr=addr, params=params, **kwargs)

    _connect_addr._isolated = True  # pyright: ignore
    asyncpg.connect_utils._connect_addr = _connect_addr  # pyright: ignore

    def target(conninfo: str, kwargs: dict[str, Any]) -> tuple[str | None, object]:
        known = {k: v for k, v in kwargs.items() if k in ("dbname", "port", "user")}
        info = conninfo_to_dict(conninfo, **known)
        name = info.get("dbname") or os.environ.get("PGDATABASE") or info.get("user")
        return (None if name is None else str(name)), info.get("port")

    sync_connect: Any = psycopg.Connection.connect.__func__  # pyright: ignore
    async_connect: Any = psycopg.AsyncConnection.connect.__func__  # pyright: ignore

    def connect(cls: Any, conninfo: str = "", **kwargs: Any) -> Any:
        check_target(*target(conninfo, kwargs))
        return sync_connect(cls, conninfo, **kwargs)

    async def aconnect(cls: Any, conninfo: str = "", **kwargs: Any) -> Any:
        check_target(*target(conninfo, kwargs))
        return await async_connect(cls, conninfo, **kwargs)

    psycopg.Connection.connect = classmethod(connect)  # pyright: ignore
    psycopg.AsyncConnection.connect = classmethod(aconnect)  # pyright: ignore
    psycopg.connect = psycopg.Connection.connect


def configure() -> None:
    family = os.environ.get(ENV_FAMILY)
    if family is None:
        for key, role in ROLES.items():
            scheme = "postgresql" if key == "CHECKPOINT_DATABASE_URL" else "postgresql+asyncpg"
            os.environ[key] = f"{scheme}://{role}:none@127.0.0.1:{DEAD_PORT}/{NO_DATABASE}"
        os.environ[ENV_MIGRATION] = NO_DATABASE
        guard()
        return
    try:
        urls = worker_urls(os.environ, family)
        index = worker_index(os.environ)
        own, migration = f"{family}_w{index}", f"{family}_m{index}"
        _allowed.update({own, migration})
        guard()
        verify(urls, own)
    except ValueError as err:
        pytest.exit(f"db_isolation: {err}", returncode=4)
    os.environ.update(urls)
    os.environ[ENV_MIGRATION] = migration


def describe() -> str:
    family = os.environ.get(ENV_FAMILY)
    if family is None:
        return "databases: none (tests that need one fail; use make test-only T=...)"
    return f"databases: {family}_w<worker>, clones of {family}_tpl"
