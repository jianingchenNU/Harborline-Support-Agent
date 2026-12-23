"""The databases the test suite runs on (M7.0, owner ruling 2026-12-22).

    python -m scripts.test_db pytest [--workers N] [--dist MODE] -- ARGS..
    python -m scripts.test_db alembic-check
    python -m scripts.test_db clean

A test never runs on the dev database `harborline`. Every git worktree has its own family of
databases, named after the path of the worktree:

    hl_t_<8 hex>_tpl      the template: the three Alembic environments and the checkpoint tables
    hl_t_<8 hex>_w<i>     what pytest worker i runs on, a fresh clone of the template
    hl_t_<8 hex>_m<i>     what worker i runs migration round trips on (tests/fakes/migration_db.py)

`pytest` builds the template when it is missing or stale (its fingerprint is the database
comment, written LAST), drops and recreates the clones, runs pytest with every database setting on
a clone, and drops the clones. `tests/fakes/db_isolation.py` (called by tests/conftest.py) then
points each worker at its own clone, asks every role `select current_database()`, and stops the
run on any other answer.

Safety: only names of this worktree's family are created or removed (`checked`, before any SQL);
one run per worktree at a time (a file lock); the superuser statements run through `docker compose
exec`, as in scripts/demo_db.py; output of a failed step is redacted (`redact`).
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts.demo_db import (
    CONNECT_ROLES,
    MAINTENANCE_DATABASE,
    OWNER,
    REPO,
    SEARCH_PATHS,
    TEMPLATE_SETUP,
    URL_SETTINGS,
    DockerPsql,
    database_url,
    host_urls,
)

ENV_FAMILY = "HARBORLINE_TEST_DB"  # the family of the run; read by tests/fakes/db_isolation.py
LOG_DIR = REPO / ".check-logs"  # git-ignored
FINGERPRINT_PREFIX = "test-template-v1:"
MAX_WORKERS = 64
ALEMBIC = {
    "app": "alembic.ini",
    "logistics": "services/logistics-mock/alembic.ini",
    "mcp": "services/commerce-mcp/alembic.ini",
}
TICKET_RANGE = 5_000  # ticket numbers per test database
# What the template is made from. A change of any of these files rebuilds it.
TEMPLATE_INPUTS = (
    "alembic.ini",
    "migrations/**/*.py",
    "services/*/alembic.ini",
    "services/*/migrations/**/*.py",
    "scripts/checkpoints_setup.py",
    "scripts/demo_db.py",
    "scripts/test_db.py",
    "packages/common/src/common/db.py",
    "uv.lock",
)


# --- names ---------------------------------------------------------------------------------------
def family(root: Path = REPO) -> str:
    """The name family of a worktree: the same path always gives the same family."""
    return "hl_t_" + hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:8]


def checked(name: str, fam: str) -> str:
    """`name` when it is a database of the family `fam`; ValueError before any SQL otherwise."""
    if not re.fullmatch(r"hl_t_[0-9a-f]{8}", fam) or not re.fullmatch(
        rf"{fam}_(tpl|[wm][0-9]{{1,2}})", name
    ):
        raise ValueError(f"not a test database of this worktree: {name!r}")
    return name


# --- output --------------------------------------------------------------------------------------
_URL_WITH_USER = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s/@'\"]*:[^\s/@'\"]*@[^\s'\"\\,;)}\]]*")
_SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|KEY|SALT|_PW$", re.I)


def secret_values(env_file: Path = REPO / ".env") -> frozenset[str]:
    """The values that must never reach a log: every secret-named setting of .env and of the
    environment, and the password of every connection string. Never printed."""
    pairs = list(os.environ.items())
    if env_file.exists():
        lines = env_file.read_text(encoding="utf-8").splitlines()
        pairs += [(k, v) for k, sep, v in (x.partition("=") for x in lines) if sep]
    found: set[str] = set()
    for key, raw in pairs:
        value = raw.strip().strip("'\"")
        if _SECRET_NAME.search(key) and not key.endswith("_FILE"):  # a path is not a secret
            found.add(value)
        found.update(re.findall(r"://[^\s/@:]*:([^\s/@]+)@", value))
    return frozenset(v for v in found if len(v) >= 12)


def redact(text: str, secrets: frozenset[str]) -> str:
    """`text` without connection strings that carry a user and a password, and without `secrets`."""
    out = _URL_WITH_USER.sub("<connection string>", text)
    for value in sorted(secrets, key=len, reverse=True):
        out = out.replace(value, "<secret>")
    return out


class StepFailed(RuntimeError):
    """A step failed; the text is redacted."""


def step(name: str, argv: Sequence[str], env: Mapping[str, str]) -> None:
    done = subprocess.run(  # noqa: S603  # argv built here from fixed parts
        list(argv), env=dict(env), cwd=REPO, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, check=False, timeout=600,
    )  # fmt: skip
    if done.returncode != 0:
        tail = "\n".join((done.stdout + done.stderr).strip().splitlines()[-25:])
        raise StepFailed(redact(f"{name} failed (exit {done.returncode})\n{tail}", secret_values()))


# --- the databases -------------------------------------------------------------------------------
class Psql(DockerPsql):
    def many(self, database: str, statements: Sequence[str]) -> None:
        """The statements in one session, each its own transaction; stops at the first error."""
        extra = [part for sql in statements[:-1] for part in ("-c", sql)]
        self._psql(database, statements[-1], *extra)


def existing(ex: Psql, fam: str) -> list[str]:
    sql = f"SELECT string_agg(datname, ',') FROM pg_database WHERE datname LIKE '{fam}\\_%'"  # noqa: S608
    return sorted(
        checked(n, fam) for n in (ex.scalar(MAINTENANCE_DATABASE, sql) or "").split(",") if n
    )


def drop_statements(names: Sequence[str], fam: str) -> list[str]:
    """The only removal in this file."""
    return [f'DROP DATABASE IF EXISTS "{checked(n, fam)}" WITH (FORCE)' for n in names]


def create_statements(name: str, fam: str, template: str | None) -> list[str]:
    """CREATE DATABASE, and what a clone does not get from its template: the search path per role
    and the CONNECT grants (as infra/postgres/bootstrap.sql gives the dev database)."""
    target = checked(name, fam)
    source = "template0" if template is None else f'"{checked(template, fam)}"'
    return [
        f"CREATE DATABASE \"{target}\" OWNER {OWNER} ENCODING 'UTF8' TEMPLATE {source}",
        # a crash of the server may lose the last commits of a throwaway database
        f'ALTER DATABASE "{target}" SET synchronous_commit = off',
        *(
            f'ALTER ROLE {role} IN DATABASE "{target}" SET search_path = {schema}'
            for role, schema in SEARCH_PATHS
        ),
        *(f'GRANT CONNECT ON DATABASE "{target}" TO {role}' for role in CONNECT_ROLES),
    ]


def ticket_number_starts(count: int) -> list[int]:
    """A range of ticket numbers per database, at a new place in every run. Mailpit is shared by
    every database (other workers, other worktrees, `make demo`) and tests find and delete mail by
    the ticket number in its subject, so two databases must not give the same one."""
    first = secrets.randbelow((99_000_000 - TICKET_RANGE * count) // TICKET_RANGE)
    return [1_000_000 + TICKET_RANGE * (first + i) for i in range(count)]


def fingerprint(root: Path = REPO) -> str:
    digest = hashlib.sha256()
    for path in sorted({p for g in TEMPLATE_INPUTS for p in root.glob(g) if p.is_file()}):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return FINGERPRINT_PREFIX + digest.hexdigest()


def environment(name: str, fam: str) -> dict[str, str]:
    """This environment with every database setting on `name` (only the database name changes)."""
    target = checked(name, fam)
    urls = host_urls()
    missing = [k for k in URL_SETTINGS if k not in urls]
    if missing:
        raise StepFailed(f"not set: {', '.join(missing)} (run make env)")
    env = {**os.environ, **{k: database_url(urls[k], target) for k in URL_SETTINGS}}
    env[ENV_FAMILY] = fam
    return env


def ensure_template(ex: Psql, fam: str) -> str:
    name, wanted = checked(f"{fam}_tpl", fam), fingerprint()
    comment = (
        f"SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = '{name}'"  # noqa: S608
    )
    if ex.scalar(MAINTENANCE_DATABASE, comment) == wanted:
        return name
    ex.many(MAINTENANCE_DATABASE, drop_statements([name], fam) + create_statements(name, fam, None))
    ex.many(name, TEMPLATE_SETUP)
    env = environment(name, fam)
    for label, ini in ALEMBIC.items():
        argv = [sys.executable, "-m", "alembic", "-c", ini, "upgrade", "head"]
        step(f"migrations of {label}", argv, env)
    step("checkpoint tables", [sys.executable, "scripts/checkpoints_setup.py"], env)
    ex.many(MAINTENANCE_DATABASE, [f"COMMENT ON DATABASE \"{name}\" IS '{wanted}'"])
    print(f"test_db: template {name} built", flush=True)
    return name


def alembic_check(ex: Psql, fam: str) -> None:
    """`alembic check` of the three environments on the template."""
    env = environment(ensure_template(ex, fam), fam)

    def check(item: tuple[str, str]) -> None:
        argv = [sys.executable, "-m", "alembic", "-c", item[1], "check"]
        step(f"alembic check of {item[0]}", argv, env)

    with ThreadPoolExecutor() as pool:
        list(pool.map(check, ALEMBIC.items()))
    print("test_db: alembic check passed (app, logistics, mcp)", flush=True)


@contextlib.contextmanager
def lock() -> Iterator[None]:
    """One run per worktree: a second one waits (its clones have the same names)."""
    LOG_DIR.mkdir(exist_ok=True)
    with (LOG_DIR / "test-db.lock").open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("test_db: another test run of this worktree is active; waiting", flush=True)
            fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def default_workers() -> int:
    """TEST_WORKERS, else one per core up to 12 (measured, plan.md §13)."""
    return int(os.environ.get("TEST_WORKERS") or min(12, os.cpu_count() or 1))


def run_pytest(ex: Psql, fam: str, workers: int, dist: str, args: Sequence[str]) -> int:
    if not 1 <= workers <= MAX_WORKERS:
        raise StepFailed(f"workers must be 1 to {MAX_WORKERS}")
    template = ensure_template(ex, fam)
    clones = [f"{fam}_{kind}{i}" for i in range(workers) for kind in "wm"]
    stale = [n for n in existing(ex, fam) if n != template]
    create = [sql for n in clones for sql in create_statements(n, fam, template)]
    ex.many(MAINTENANCE_DATABASE, drop_statements(stale, fam) + create)
    with ThreadPoolExecutor() as pool:
        statements = (
            f"SELECT setval('app.ticket_no_seq', {n})" for n in ticket_number_starts(len(clones))
        )
        list(pool.map(ex.run, clones, statements))
    argv = [sys.executable, "-m", "pytest"]
    if workers > 1:
        # a dead worker is a failed run, never a silent replacement
        argv += ["-n", str(workers), "--dist", dist, "--max-worker-restart", "0"]
    try:
        # never `harborline`: even before a worker picks its own clone, the settings name clone 0
        env = environment(f"{fam}_w0", fam)
        return subprocess.run([*argv, *args], env=env, cwd=REPO, check=False).returncode  # noqa: S603
    finally:
        ex.many(MAINTENANCE_DATABASE, drop_statements(clones, fam))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.test_db")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("pytest", help="run pytest on fresh clones: pytest [options] -- ARGS")
    p.add_argument("--workers", type=int, default=default_workers())
    p.add_argument("--dist", default="loadfile")
    p.add_argument("args", nargs="*")
    sub.add_parser("alembic-check", help="alembic check of the three environments")
    sub.add_parser("clean", help="drop every test database of this worktree")
    args = parser.parse_args(argv)
    ex, fam = Psql(), family()
    try:
        with lock():
            if args.command == "pytest":
                return run_pytest(ex, fam, args.workers, args.dist, args.args)
            if args.command == "alembic-check":
                alembic_check(ex, fam)
                return 0
            names = existing(ex, fam)
            if names:
                ex.many(MAINTENANCE_DATABASE, drop_statements(names, fam))
            print(f"test_db: {len(names)} database(s) dropped")
            return 0
    except (StepFailed, RuntimeError) as exc:
        print(f"test_db: {redact(str(exc), secret_values())}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
