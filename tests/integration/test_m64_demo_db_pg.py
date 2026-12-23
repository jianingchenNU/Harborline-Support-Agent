# ruff: noqa: PT011, S608
"""M6.4, owner ruling 2026-12-21: `make demo` runs on its own database. The real thing, on the
dev Postgres server, with THROWAWAY names (never the real demo database or template).

Seam used (see test_m64_demo_db.py): every function takes `allowed=`, so this test injects two
unique names `harborline_demo_it_<hex>` / `harborline_demo_template_it_<hex>`; the real constants
stay the only names without an injected list. `DockerPsql()` is the real executor (superuser
through `docker compose exec -T postgres psql`). The test
- creates a template with a table and a row, resets the demo database from it, writes a row, resets
  again (the row is gone, the template's row is there),
- checks that the row counts of the database the test runs on (M7.0: the worker's clone, no longer
  the dev database), for the tables a demo run touches, are unchanged and
  that every database that existed before still exists,
- drops only the two databases it created, through the guarded function.
It deletes no row anywhere (a database it made itself is dropped whole).
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import psycopg
import pytest
from sqlalchemy.engine import make_url

from fakes import deployed
from fakes.m54a_pg import settings
from fakes.m64_demo_db import demo_db

pytestmark = pytest.mark.integration

TABLES = ["app.users", "app.kb_documents", "app.kb_chunks", "app.tickets", "app.messages"]


def dev_dsn() -> str:
    url = deployed.checked_url(settings().database_url, "owner", "DATABASE_URL")
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


def dev_counts() -> dict[str, int]:
    with psycopg.connect(dev_dsn(), autocommit=True) as conn:
        out: dict[str, int] = {}
        for table in TABLES:
            row = conn.execute(f"select count(*) from {table}").fetchone()  # type: ignore[call-overload]
            assert row is not None
            out[table] = int(row[0])
        return out


# Databases other test runs create and drop at the same time (the list is cluster-wide): the clones
# of other pytest workers and of other worktrees, and the throwaway names of this very test there.
OF_OTHER_RUNS = re.compile(r"hl_t_[0-9a-f]{8}_\w+|harborline_demo_(?:template_)?it_[0-9a-f]{10}")


def database_names(ex: Any, *own: str) -> set[str]:
    """Every database of the server but those of other test runs; `own` and the database this
    test runs on always count."""
    raw = ex.scalar("postgres", "select string_agg(datname, ',') from pg_database")
    assert raw
    mine = {*own, make_url(dev_dsn()).database}
    return {n for n in raw.split(",") if n in mine or not OF_OTHER_RUNS.fullmatch(n)}


@pytest.fixture
def names() -> tuple[str, str, frozenset[str]]:
    tag = uuid.uuid4().hex[:10]
    demo, template = f"harborline_demo_it_{tag}", f"harborline_demo_template_it_{tag}"
    return demo, template, frozenset({demo, template})


def test_reset_recreates_the_demo_database_from_the_template_and_touches_nothing_else(
    names: tuple[str, str, frozenset[str]],
) -> None:
    m = demo_db()
    demo, template, allowed = names
    ex = m.DockerPsql()
    before_names = database_names(ex, demo, template)
    before_counts = dev_counts()
    try:
        m.create_database(ex, template, allowed=allowed)
        ex.run(template, "create table public.m64_probe (id int primary key, note text)")
        ex.run(template, "insert into public.m64_probe values (1, 'from the template')")

        m.reset(ex, demo=demo, template=template, allowed=allowed)
        assert ex.scalar(demo, "select current_database()") == demo
        assert ex.scalar(demo, "select count(*) from public.m64_probe") == "1"

        ex.run(demo, "insert into public.m64_probe values (2, 'written by a demo run')")
        assert ex.scalar(demo, "select count(*) from public.m64_probe") == "2"

        m.reset(ex, demo=demo, template=template, allowed=allowed)
        assert ex.scalar(demo, "select count(*) from public.m64_probe") == "1"
        assert ex.scalar(demo, "select note from public.m64_probe") == "from the template"
        assert ex.scalar(template, "select count(*) from public.m64_probe") == "1"

        during = database_names(ex, demo, template)
        assert during - before_names == {demo, template}
        assert before_names <= during, "no database that existed before was dropped"
    finally:
        for name in (demo, template):
            m.drop_database(ex, name, allowed=allowed)
    after = database_names(ex, demo, template)
    assert after == before_names, "the test left no database behind"
    assert dev_counts() == before_counts, "the dev database's tables were not touched"


def test_the_guard_refuses_the_real_names_on_the_real_server(
    names: tuple[str, str, frozenset[str]],
) -> None:
    m = demo_db()
    _demo, _template, allowed = names
    ex = m.DockerPsql()
    before = database_names(ex)
    for real in ("harborline", "odoo", "langfuse", "postgres", "harborline_migrations_test"):
        with pytest.raises(ValueError):
            m.drop_database(ex, real, allowed=allowed)
        with pytest.raises(ValueError):
            m.reset(ex, demo=real, template=next(iter(allowed)), allowed=allowed)
    assert database_names(ex) == before


def test_a_role_setting_and_the_connect_grant_reach_the_new_database(
    names: tuple[str, str, frozenset[str]],
) -> None:
    """CREATE DATABASE ... TEMPLATE clones neither role settings nor database grants; reset
    applies them, so logistics and mcp find their schema and every runtime role may connect."""
    m = demo_db()
    demo, template, allowed = names
    ex = m.DockerPsql()
    try:
        m.create_database(ex, template, allowed=allowed)
        ex.run(template, "create schema if not exists logistics")
        m.reset(ex, demo=demo, template=template, allowed=allowed)
        settings_of = ex.scalar(
            "postgres",
            "select string_agg(r.rolname || '=' || s, ';' order by r.rolname) "
            "from pg_db_role_setting rs join pg_roles r on r.oid = rs.setrole "
            "join pg_database d on d.oid = rs.setdatabase "
            f"cross join unnest(rs.setconfig) s where d.datname = '{demo}'",
        )
        assert settings_of
        assert "logistics=search_path=logistics" in settings_of
        assert "mcp=search_path=mcp" in settings_of
        assert "mcp_app=search_path=mcp" in settings_of
        for role in ("mcp", "mcp_app", "app_worker", "app_api", "logistics"):
            can = ex.scalar(
                "postgres", f"select has_database_privilege('{role}', '{demo}', 'CONNECT')"
            )
            assert can == "t", role
    finally:
        for name in (demo, template):
            m.drop_database(ex, name, allowed=allowed)
