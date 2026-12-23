# ruff: noqa: S603, PT018
"""M7.0: the suite never runs on the dev database, and a run that cannot isolate itself stops.

The dangerous URLs in this file point at port 1, where nothing listens: a broken guard fails the
test, it does not reach a database."""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import asyncpg
import psycopg
import pytest
from scripts import test_db
from sqlalchemy.engine import make_url

from fakes import db_isolation as iso

REPO = Path(__file__).resolve().parents[3]
FAMILY = "hl_t_0123abcd"
PASSWORD = "made-up-password"
FOREIGN = [
    "harborline",
    "harborline_demo",
    "harborline_demo_template",
    "harborline_migrations_test",
    "odoo",
    "langfuse",
    "postgres",
    "template1",
    "hl_t_89abcdef_w0",  # another worktree
    f"{FAMILY}_x0",
    f"{FAMILY}_w100",
    f"{FAMILY}_w0; drop database harborline",
]


def urls(database: str) -> dict[str, str]:
    return {
        key: f"postgresql://{role}:{PASSWORD}@127.0.0.1:1/{database}"
        for key, role in iso.ROLES.items()
    }


# --- names: nothing outside the worktree's family is created or removed ---------------------------
@pytest.mark.parametrize("name", [*FOREIGN, "", "template0", f"{FAMILY}_w0\n"])
def test_a_foreign_database_is_refused_before_any_sql(name: str) -> None:
    with pytest.raises(ValueError, match="not a test database"):
        test_db.drop_statements([f"{FAMILY}_w0", name], FAMILY)
    with pytest.raises(ValueError, match="not a test database"):
        test_db.create_statements(name, FAMILY, None)
    with pytest.raises(ValueError, match="not a test database"):
        test_db.create_statements(f"{FAMILY}_w0", FAMILY, name)
    with pytest.raises(ValueError, match="not a test database"):
        test_db.environment(name, FAMILY)


def test_two_worktrees_have_different_families(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    assert test_db.family(a) == test_db.family(a) != test_db.family(b)
    assert test_db.checked(f"{test_db.family(a)}_tpl", test_db.family(a))


# --- the settings of a worker ---------------------------------------------------------------------
def test_each_worker_gets_its_own_clone_for_every_role() -> None:
    env = {**urls(f"{FAMILY}_w0"), "PYTEST_XDIST_WORKER": "gw7"}
    assert iso.worker_urls(env, FAMILY) == urls(f"{FAMILY}_w7")


@pytest.mark.parametrize("name", FOREIGN)
@pytest.mark.parametrize("key", list(iso.ROLES))
def test_one_setting_on_a_foreign_database_is_enough_to_refuse(key: str, name: str) -> None:
    env = {**urls(f"{FAMILY}_w0"), key: urls(name)[key]}
    with pytest.raises(ValueError, match=key) as err:
        iso.worker_urls(env, FAMILY)
    assert PASSWORD not in str(err.value)


@pytest.mark.parametrize("key", list(iso.ROLES))
def test_a_missing_setting_or_another_role_is_refused(key: str) -> None:
    env = urls(f"{FAMILY}_w0")
    with pytest.raises(ValueError, match=f"{key} is not set"):
        iso.worker_urls({k: v for k, v in env.items() if k != key}, FAMILY)
    with pytest.raises(ValueError, match=f"{key} has the role"):
        iso.worker_urls({**env, key: env[key].replace("://", "://x")}, FAMILY)


# --- a real pytest process whose override failed --------------------------------------------------
def inner_pytest(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    """pytest on one small file of this suite, without the settings of the outer run."""
    dropped = {*iso.ROLES, iso.ENV_FAMILY, iso.ENV_MIGRATION, "PYTEST_XDIST_WORKER"}
    clean = {k: v for k, v in os.environ.items() if k not in dropped}
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args,
         "tests/unit/tooling/test_makefile_up_builds.py"],
        cwd=REPO, env={**clean, **env}, capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip


@pytest.mark.parametrize("workers", [(), ("-n", "2", "--max-worker-restart", "0")])
@pytest.mark.parametrize("database", ["harborline", f"{FAMILY}_w0"])
def test_a_run_without_its_databases_stops_and_runs_no_test(
    database: str, workers: tuple[str, ...]
) -> None:
    """The settings still name the dev database, or name a clone that cannot be reached."""
    done = inner_pytest({**urls(database), iso.ENV_FAMILY: FAMILY}, *workers)
    out = done.stdout + done.stderr
    assert done.returncode not in (0, 5), out
    assert " passed" not in out, out
    assert "db_isolation" in out, out
    assert PASSWORD not in out


def test_a_plain_pytest_has_no_database_at_all() -> None:
    """Without a family the settings of the caller are replaced, so .env is never the answer."""
    done = inner_pytest({}, "-q")
    assert done.returncode == 0, done.stdout + done.stderr
    code = (
        "import os; os.environ.pop('HARBORLINE_TEST_DB', None);"
        "from fakes import db_isolation as i; i.configure();"
        "from common.config import Settings; from sqlalchemy.engine import make_url;"
        "s = Settings(_env_file='.env');"
        "u = [make_url(os.environ[k]) for k in i.ROLES];"
        "assert make_url(s.database_url.get_secret_value()) == u[0];"
        "print({(x.port, x.database) for x in u})"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(["tests", "."]), "DATABASE_URL": "x"}
    got = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True,
        timeout=60, check=False,
    )  # fmt: skip
    assert got.returncode == 0, got.stderr
    assert got.stdout.strip() == str({(iso.DEAD_PORT, iso.NO_DATABASE)})


# --- this very process ----------------------------------------------------------------------------
@pytest.fixture
def expected_refusals() -> Iterator[list[str]]:
    """The autouse check of tests/conftest.py fails a test that was refused; these want it."""
    before = len(iso.refusals)
    seen: list[str] = []
    yield seen
    assert iso.refusals[before:] == seen
    del iso.refusals[before:]


async def test_no_driver_of_this_process_reaches_the_dev_database(
    expected_refusals: list[str],
) -> None:
    args = {"host": "127.0.0.1", "port": 2, "user": "app"}  # nothing listens on port 2 either
    dsn = "postgresql://app@127.0.0.1:2/harborline"
    with pytest.raises(iso.RefusedDatabase):
        await asyncpg.connect(database="harborline", **args)
    with pytest.raises(iso.RefusedDatabase):
        await asyncpg.connect(dsn)
    with pytest.raises(iso.RefusedDatabase):
        psycopg.connect(dsn)
    with pytest.raises(iso.RefusedDatabase):
        psycopg.connect(dbname="harborline", **args)
    with pytest.raises(iso.RefusedDatabase):
        await psycopg.AsyncConnection.connect(dsn)
    expected_refusals.extend(["harborline"] * 5)


async def test_an_engine_of_the_product_is_refused_too(expected_refusals: list[str]) -> None:
    from common.db import create_engine

    engine = create_engine("postgresql+asyncpg://app:x@127.0.0.1:2/harborline")
    with pytest.raises(iso.RefusedDatabase):
        async with engine.connect():
            pass
    await engine.dispose()
    expected_refusals.append("harborline")


@pytest.mark.parametrize("key", list(iso.ROLES))
def test_every_role_of_this_run_is_on_the_clone_of_this_worker(key: str) -> None:
    family = os.environ.get(iso.ENV_FAMILY)
    assert family is not None, "run this through make test-only T=..."
    own = f"{family}_w{iso.worker_index(os.environ)}"
    dsn = os.environ[key].replace("postgresql+asyncpg://", "postgresql://")
    with psycopg.connect(dsn) as conn:
        row = conn.execute("select current_database(), current_user").fetchone()
    assert row == (own, iso.ROLES[key])


# --- output: nothing secret reaches a log --------------------------------------------------------
@pytest.mark.parametrize(
    "line",
    [
        "postgresql+asyncpg://app:0f9d8c7b6a5e4d3c@127.0.0.1:15432/harborline",
        "E  OperationalError('postgresql://app_worker:0f9d8c7b6a5e4d3c@db/x?options=-c')",
        "redis://:0f9d8c7b6a5e4d3c@127.0.0.1:16379/1",
        "password authentication: 0f9d8c7b6a5e4d3c",
    ],
)
def test_redact_removes_connection_strings_and_secrets(line: str) -> None:
    out = test_db.redact(f"before {line} after", frozenset({"0f9d8c7b6a5e4d3c"}))
    assert "0f9d8c7b6a5e4d3c" not in out
    assert "127.0.0.1" not in out and "@db" not in out
    assert out.startswith("before ") and out.endswith(" after")


def test_secret_values_come_from_the_env_file(tmp_path: Path) -> None:
    env = tmp_path / "scratch.env"
    env.write_text(
        "APP_DB_PASSWORD=aaaaaaaaaaaaaaaa\nVALKEY_URL=redis://:bbbbbbbbbbbbbbbb@h/1\n"
        "ODOO_API_KEY_FILE=.secrets/odoo_api_key\nPG_PORT=15432\n",
        encoding="utf-8",
    )
    got = test_db.secret_values(env)
    assert {"aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"} <= got
    assert ".secrets/odoo_api_key" not in got and "15432" not in got


def test_every_database_of_a_run_has_its_own_range_of_ticket_numbers() -> None:
    for _ in range(200):
        starts = test_db.ticket_number_starts(48)
        assert len(set(starts)) == 48
        assert min(b - a for a, b in itertools.pairwise(starts)) >= test_db.TICKET_RANGE
        # above every number of a dev or demo database, at most eight digits like a real one
        assert starts[0] >= 1_000_000 and starts[-1] + test_db.TICKET_RANGE <= 99_999_999


def test_the_databases_of_this_worker_do_not_start_at_the_first_ticket_number() -> None:
    """Mailpit is shared: a mail of `make demo` about ticket 100001 was taken for one of a test."""
    url = make_url(os.environ["DATABASE_URL"]).set(drivername="postgresql")
    seen: list[int] = []  # the range of each database
    for name in (url.database, os.environ[iso.ENV_MIGRATION]):
        dsn = url.set(database=name).render_as_string(hide_password=False)
        with psycopg.connect(dsn) as conn:
            row = conn.execute("SELECT last_value FROM app.ticket_no_seq").fetchone()
        assert row is not None
        assert row[0] >= 1_000_000
        seen.append(row[0] // test_db.TICKET_RANGE)
    assert seen[0] != seen[1]
