"""Pins of the database that migration round trips run on (owner ruling 2026-12-21).

`infra/postgres/bootstrap.sql` (pg-bootstrap, on every `make up` and in CI) idempotently creates
`harborline_migrations_test` owned by the owner role `app` (the role the migrations run as), with
the extension and the schema the migrations need, and never drops anything. `app` gets no CREATEDB
and no superuser. No test and no Makefile target reaches `alembic downgrade` except through the
`migration_db` fixture. Since M7.0 the tests run on a clone per pytest worker (scripts/test_db.py)
and no longer use this database; the bootstrap still creates it.
"""

from __future__ import annotations

import re
from pathlib import Path

from fakes.llm_api import REPO

BOOTSTRAP = REPO / "infra" / "postgres" / "bootstrap.sql"
NAME = "harborline_migrations_test"


def sql() -> str:
    return BOOTSTRAP.read_text(encoding="utf-8")


def test_the_bootstrap_creates_the_migration_database_idempotently_for_the_owner_role() -> None:
    text = sql()
    create = re.search(
        rf"'CREATE DATABASE {NAME}[^;]*?'\s+WHERE NOT EXISTS\s*\([^)]*\)\s*\\gexec", text, re.S
    )
    assert create, "CREATE DATABASE through `WHERE NOT EXISTS ... \\gexec`"
    assert re.search(r"OWNER app\b", create.group(0))
    assert f"datname = '{NAME}'" in create.group(0)


def test_the_migration_database_has_the_extension_schema_and_search_path_the_migrations_need() -> (
    None
):
    text = sql()
    tail = text[text.index(f"\\connect {NAME}") :]
    assert "CREATE EXTENSION IF NOT EXISTS vector" in tail
    assert re.search(r"CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION app", tail)
    assert "\\connect harborline" in text, "the dev database section is still there"


def test_the_bootstrap_never_drops_anything() -> None:
    assert not re.search(r"\bDROP\s+(DATABASE|ROLE|SCHEMA|TABLE|OWNED)\b", sql(), re.I)


def test_the_app_role_gets_no_createdb_and_no_superuser() -> None:
    for line in sql().splitlines():
        if re.search(r"\b(ALTER|CREATE) ROLE app\b(?!_)", line):
            assert not re.search(r"CREATEDB|SUPERUSER|CREATEROLE", line, re.I), line


# --- no downgrade outside the fixture ---
# a call of `alembic downgrade` (command line, helper or API) in any form
DOWNGRADE = re.compile(
    r"alembic\s+(?:-c\s+\S+\s+)?downgrade|alembic\.command\.downgrade"
    r"|alembic\(\s*[\"']downgrade[\"']"
)
THROUGH_THE_FIXTURE = re.compile(r"\b(?:migration_db|mdb)\.alembic\(")


def test_no_test_reaches_alembic_downgrade_except_through_the_fixture() -> None:
    offenders: list[str] = []
    for path in sorted((REPO / "tests").rglob("*.py")):
        if path.name == Path(__file__).name:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if DOWNGRADE.search(line) and not THROUGH_THE_FIXTURE.search(line):
                offenders.append(f"{path.relative_to(REPO).as_posix()}:{n}")
    assert offenders == [], offenders


def test_no_makefile_target_or_script_runs_alembic_downgrade() -> None:
    files = [REPO / "Makefile", *REPO.glob("services/*/Makefile"), *REPO.glob("scripts/*.sh")]
    assert [f.name for f in files if DOWNGRADE.search(f.read_text(encoding="utf-8"))] == []
