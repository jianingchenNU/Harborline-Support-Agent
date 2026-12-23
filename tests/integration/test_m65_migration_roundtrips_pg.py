"""M6.5 migration round trips on their own database (owner ruling 2026-12-21).

The database of `fakes.migration_db` (scripts/test_db.py) is owned by the owner role the migrations
run as, and the app role can neither create databases nor is a superuser. On it: head -> 0010 ->
head with a `handoff` notification present: the downgrade discards the row its constraint cannot
hold, the upgrade accepts the kind again; `alembic check` is clean each time.
"""

from __future__ import annotations

import uuid

import psycopg
import pytest

from fakes import deployed
from fakes.m54a_pg import settings
from fakes.migration_db import DATABASE, MigrationDb, url_of

pytestmark = pytest.mark.integration


def test_the_migration_database_exists_and_belongs_to_the_owner_role(
    migration_db: MigrationDb,
) -> None:
    with migration_db.connect() as c:
        db, owner = c.execute(
            "SELECT datname, pg_get_userbyid(datdba) FROM pg_database"
            " WHERE datname = current_database()"
        ).fetchone() or (None, None)
        role = c.execute("SELECT current_user").fetchone()
    assert db == DATABASE
    assert owner == "app", "the owner role the migrations run as"
    assert role == ("app",)


def test_the_app_role_has_no_createdb_and_no_superuser(migration_db: MigrationDb) -> None:
    flags = migration_db.scalar(
        "SELECT rolcreatedb OR rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = 'app'"
    )
    assert flags is False


def test_the_url_differs_from_the_dev_url_only_in_the_database_name() -> None:
    from sqlalchemy.engine import make_url

    dev = deployed.checked_url(settings().database_url, "owner", "DATABASE_URL")
    url, dsn = url_of(dev)
    a, b = make_url(dev), make_url(url)
    assert b.database == DATABASE
    assert a.database != DATABASE
    assert (a.username, a.password, a.host, a.port) == (b.username, b.password, b.host, b.port)
    assert a.drivername == b.drivername
    assert make_url(dsn).drivername == "postgresql"


def test_head_to_0010_and_back_with_a_handoff_row_present(migration_db: MigrationDb) -> None:
    up = migration_db.alembic("upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    assert migration_db.alembic("check").returncode == 0
    ticket = uuid.uuid4()
    insert = (
        "INSERT INTO app.notifications (recipient, kind, ticket_id)"
        " VALUES ('pool:specialist', 'handoff', %s)"
    )
    with migration_db.connect() as c:
        c.execute("INSERT INTO app.tickets (id, status) VALUES (%s, 'triaged')", (ticket,))
        c.execute(insert, (ticket,))
    try:
        down = migration_db.alembic("downgrade", "0010")
        assert down.returncode == 0, down.stdout + down.stderr
        left = migration_db.scalar("SELECT count(*) FROM app.notifications WHERE kind = 'handoff'")
        assert left == 0, "the downgrade discards the rows its constraint cannot hold"
        with migration_db.connect() as c, pytest.raises(psycopg.errors.CheckViolation):
            c.execute(insert, (ticket,))
    finally:
        again = migration_db.alembic("upgrade", "head")
    assert again.returncode == 0, again.stdout + again.stderr
    with migration_db.connect() as c:
        c.execute(insert, (ticket,))  # accepted again
    cur = migration_db.alembic("current")
    assert "0012 (head)" in cur.stdout + cur.stderr
    assert migration_db.alembic("check").returncode == 0
