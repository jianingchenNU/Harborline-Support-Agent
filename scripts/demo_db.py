"""`make demo` runs on its own database (M6.4, owner ruling 2026-12-21).

    python scripts/demo_db.py template      # build harborline_demo_template when missing or stale
    python scripts/demo_db.py reset         # recreate harborline_demo from the template
    python scripts/demo_db.py run -- CMD..  # run CMD with every database setting on harborline_demo

The demo never touches the dev database `harborline`: the template is built once from the
repository (the three Alembic environments, the LangGraph checkpoint tables, the KB ingest, the
demo accounts, and the logistics rows of every order of the four demo buyers from data/build
with the simulation clock at 2026-12-09T00:00:00Z) and each `make demo` recreates
`harborline_demo` from it. Nothing is read from the dev database.

Safety:
- Only the two names below are ever created or removed (`checked_name`, applied inside every
  function that issues such a statement, before any SQL). Removal happens in one function only.
- The superuser statements run through `docker compose exec -T postgres psql` (no password is
  passed, none is created; no role gets the right to create databases).
- A child process gets the host settings' connection strings with only the database name
  replaced (and Valkey database 2 for the demo); its output is not echoed, and a failed step
  reports the step's name and the exception type only. Nothing here prints a connection string.
- The template's fingerprint (its inputs: the migrations, kb/, the rag code, the demo cases, the
  seed rows it uses and this script) is its database comment, written LAST: a template whose
  build failed has none and is rebuilt on the next run.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

REPO = Path(__file__).resolve().parents[1]
SEED_DIR = REPO / "data" / "build"

DEMO_DATABASE = "harborline_demo"
TEMPLATE_DATABASE = "harborline_demo_template"
ALLOWED = frozenset({DEMO_DATABASE, TEMPLATE_DATABASE})
# Belt and braces: even an injected list (the integration test's throwaway names) cannot name a
# database outside this family.
_FAMILY = re.compile(r"harborline_demo[a-z0-9_]*")
MAINTENANCE_DATABASE = "postgres"
OWNER = "app"  # as the dev database (infra/postgres/init): the migrations run as `app`

# infra/postgres/bootstrap.sql gives these on the dev database; a new database gets neither from
# its template, so `reset` (and the template build) apply them.
SEARCH_PATHS = (("logistics", "logistics"), ("mcp", "mcp"), ("mcp_app", "mcp"))
CONNECT_ROLES = ("app_api", "app_worker", "logistics", "mcp", "mcp_app")

DEMO_BUYERS = ("B-12931", "B-17873", "B-16923", "B-16353")
SIM_CLOCK = "2026-12-09T00:00:00Z"
DEMO_SUPERVISOR = "demo-supervisor@harborline.example"
# (email, name, roles): `make demo` approves by script with the first; people sign in to the
# console with the others (`make demo-ui`). The template holds no access token of any of them.
DEMO_ACCOUNTS = (
    (DEMO_SUPERVISOR, "Demo supervisor", "supervisor,finance"),
    ("demo-sam@harborline.example", "Sam", "supervisor"),
    ("demo-fei@harborline.example", "Fei", "finance"),
    ("demo-lee@harborline.example", "Lee", "specialist"),
)
DEMO_VALKEY_DB = "2"

# env name of each setting the children read a database from
URL_SETTINGS = (
    "DATABASE_URL",
    "API_DATABASE_URL",
    "MCP_DATABASE_URL",
    "MCP_MIGRATE_DATABASE_URL",
    "CHECKPOINT_DATABASE_URL",
    "LOGISTICS_DATABASE_URL",
)
VALKEY_SETTING = "VALKEY_URL"

FINGERPRINT_PREFIX = "demo-template-v1:"
_FINGERPRINT = re.compile(r"[A-Za-z0-9:._-]{1,200}")


class StepFailed(RuntimeError):
    """A build step failed; the text names the step and the exception type, nothing else."""


class Executor(Protocol):
    def run(self, database: str, sql: str) -> None: ...
    def scalar(self, database: str, sql: str) -> str | None: ...


# --- the name guard ------------------------------------------------------------------------------
def checked_name(name: str, allowed: frozenset[str] = ALLOWED) -> str:
    """`name` when it is one of the allowed demo databases; ValueError before any SQL otherwise."""
    if not isinstance(name, str) or name not in allowed or not _FAMILY.fullmatch(name):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError(f"not a demo database name: {name!r}")
    return name


def _ident(name: str) -> str:
    return f'"{name}"'  # a checked name is [a-z0-9_] only


def drop_database(ex: Executor, name: str, *, allowed: frozenset[str] = ALLOWED) -> None:
    """The only removal in this file: a demo database, with its open sessions ended."""
    target = checked_name(name, allowed)
    ex.run(MAINTENANCE_DATABASE, f"DROP DATABASE IF EXISTS {_ident(target)} WITH (FORCE)")


def create_database(
    ex: Executor, name: str, *, template: str | None = None, allowed: frozenset[str] = ALLOWED
) -> None:
    target = checked_name(name, allowed)
    source = "template0" if template is None else _ident(checked_name(template, allowed))
    if template is not None and template == target:
        raise ValueError("a database cannot be its own template")
    ex.run(
        MAINTENANCE_DATABASE,
        f"CREATE DATABASE {_ident(target)} OWNER {OWNER} ENCODING 'UTF8' TEMPLATE {source}",
    )


def apply_role_settings(ex: Executor, name: str, *, allowed: frozenset[str] = ALLOWED) -> None:
    """Per-database search paths and CONNECT grants, as bootstrap.sql gives the dev database."""
    target = checked_name(name, allowed)
    for role, schema in SEARCH_PATHS:
        ex.run(
            MAINTENANCE_DATABASE,
            f"ALTER ROLE {role} IN DATABASE {_ident(target)} SET search_path = {schema}",
        )
    for role in CONNECT_ROLES:
        ex.run(MAINTENANCE_DATABASE, f"GRANT CONNECT ON DATABASE {_ident(target)} TO {role}")


def reset(
    ex: Executor,
    *,
    demo: str = DEMO_DATABASE,
    template: str = TEMPLATE_DATABASE,
    allowed: frozenset[str] = ALLOWED,
) -> None:
    """Recreate the demo database from the template (a demo run's rows go with it)."""
    target, source = checked_name(demo, allowed), checked_name(template, allowed)
    if target == source:
        raise ValueError("the demo database and its template are different databases")
    drop_database(ex, target, allowed=allowed)
    create_database(ex, target, template=source, allowed=allowed)
    apply_role_settings(ex, target, allowed=allowed)


def template_comment(ex: Executor, name: str, *, allowed: frozenset[str] = ALLOWED) -> str | None:
    target = checked_name(name, allowed)
    sql = "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = '%s'"
    return ex.scalar(MAINTENANCE_DATABASE, sql % target)  # a checked name: [a-z0-9_] only


def ensure_template(
    ex: Executor,
    build: Callable[[], None],
    fingerprint: str,
    *,
    template: str = TEMPLATE_DATABASE,
    allowed: frozenset[str] = ALLOWED,
) -> bool:
    """Build the template when it is missing or its comment is not `fingerprint` (True when it
    rebuilt). The comment is written last, after `build()` returned."""
    target = checked_name(template, allowed)
    if not _FINGERPRINT.fullmatch(fingerprint):
        raise ValueError("a fingerprint is letters, digits and :._- only")
    if template_comment(ex, target, allowed=allowed) == fingerprint:
        return False
    drop_database(ex, target, allowed=allowed)
    create_database(ex, target, allowed=allowed)
    build()
    ex.run(MAINTENANCE_DATABASE, f"COMMENT ON DATABASE {_ident(target)} IS '{fingerprint}'")
    return True


class DockerPsql:
    """The superuser of the dev Postgres container, through `docker compose exec -T postgres
    psql` (one statement per call). Its error text is psql's own (statements carry no secret)."""

    def __init__(self, repo: Path = REPO) -> None:
        self._base = [
            "docker",
            "compose",
            "--env-file",
            str(repo / ".env"),
            "-f",
            str(repo / "infra" / "compose.dev.yml"),
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "postgres",
            "-X",
            "-q",
            "-v",
            "ON_ERROR_STOP=1",
        ]

    def _psql(self, database: str, sql: str, *extra: str) -> str:
        done = subprocess.run(  # noqa: S603  # fixed argv; the statement is one argument
            [*self._base, *extra, "-d", database, "-c", sql],
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
        if done.returncode != 0:
            last = (done.stderr.strip().splitlines() or ["no message"])[-1]
            raise RuntimeError(f"psql on {database} failed: {last}")
        return done.stdout

    def run(self, database: str, sql: str) -> None:
        self._psql(database, sql)

    def scalar(self, database: str, sql: str) -> str | None:
        out = self._psql(database, sql, "-t", "-A").strip()
        return out or None


# --- connection strings --------------------------------------------------------------------------
def database_url(url: str, database: str) -> str:
    """`url` with only the database name replaced. A string that is not a database URL raises
    a ValueError that does not quote it."""
    from sqlalchemy.engine import make_url

    try:
        parsed = make_url(url)
    except Exception:
        raise ValueError("not a database URL (not shown)") from None
    if not parsed.drivername.startswith("postgresql") or not parsed.host or not parsed.database:
        raise ValueError("not a database URL with a host and a database (not shown)")
    return parsed.set(database=database).render_as_string(hide_password=False)


def _valkey_url(url: str, number: str) -> str:
    head, sep, tail = url.rpartition("/")
    if not sep or not tail.isdigit() or "//" not in head + sep:
        raise ValueError("not a Valkey URL ending in a database number (not shown)")
    return f"{head}/{number}"


def child_environment(
    environ: Mapping[str, str], urls: Mapping[str, str], database: str
) -> dict[str, str]:
    """`environ` with every given setting re-pointed at `database` (only the name changes); for
    the demo database Valkey moves to database 2, for the template it stays."""
    target = checked_name(database)
    out = dict(environ)
    for key, value in urls.items():
        if key == VALKEY_SETTING:
            out[key] = _valkey_url(value, DEMO_VALKEY_DB) if target == DEMO_DATABASE else value
        else:
            out[key] = database_url(value, target)
    return out


def host_urls() -> dict[str, str]:
    """The host settings' connection strings by env name (only those that are set)."""
    from logistics_mock.config import get_settings as logistics_settings

    from common.config import get_settings

    s = get_settings()
    secrets = {
        "DATABASE_URL": s.database_url,
        "API_DATABASE_URL": s.api_database_url,
        "MCP_DATABASE_URL": s.mcp_database_url,
        "MCP_MIGRATE_DATABASE_URL": s.mcp_migrate_database_url,
        "CHECKPOINT_DATABASE_URL": s.checkpoint_database_url,
        VALKEY_SETTING: s.valkey_url,
    }
    out = {k: v.get_secret_value() for k, v in secrets.items() if v is not None}
    out["LOGISTICS_DATABASE_URL"] = logistics_settings().database_url.get_secret_value()
    return out


async def _current_database(url: str) -> str:
    from sqlalchemy import text

    from common.db import create_engine

    engine = create_engine(url)
    try:
        async with engine.connect() as conn:
            return str((await conn.execute(text("SELECT current_database()"))).scalar_one())
    finally:
        await engine.dispose()


def async_url(url: str) -> str:
    """`url` with an async driver for the check: a plain `postgresql://` string (the
    checkpointer's, for psycopg) or a psycopg driver becomes `postgresql+asyncpg`; the host,
    role and database stay."""
    from sqlalchemy.engine import make_url

    try:
        parsed = make_url(url)
    except Exception:
        raise ValueError("a connection string cannot be parsed") from None
    if parsed.drivername in ("postgresql", "postgres", "postgresql+psycopg", "postgresql+psycopg2"):
        parsed = parsed.set(drivername="postgresql+asyncpg")
    return parsed.render_as_string(hide_password=False)


def verify_databases(env: Mapping[str, str], database: str) -> None:
    """Every connection string `run` hands to the child (`URL_SETTINGS`: DATABASE_URL,
    API_DATABASE_URL, MCP_DATABASE_URL, MCP_MIGRATE_DATABASE_URL, CHECKPOINT_DATABASE_URL,
    LOGISTICS_DATABASE_URL; each that is set) reaches `database` (`select current_database()`
    over it, the checkpointer's plain URL through an async driver)."""
    for key in URL_SETTINGS:
        if key not in env:
            continue

        def check(key: str = key) -> None:
            found = asyncio.run(_current_database(async_url(env[key])))
            if found != database:
                raise RuntimeError(f"{key} reaches {found!r}, not {database!r}")

        run_inline(f"current_database of {key}", check)


# --- steps ---------------------------------------------------------------------------------------
def run_step(name: str, argv: Sequence[str], env: Mapping[str, str]) -> None:
    """Run one child with exactly `env`; its output is discarded (it may quote a setting)."""
    try:
        subprocess.run(  # noqa: S603  # argv built here from fixed parts
            list(argv),
            env=dict(env),
            cwd=REPO,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=3600,
        )
    except Exception as exc:
        raise StepFailed(f"step failed: {name} ({type(exc).__name__})") from None


def run_inline(name: str, action: Callable[[], None]) -> None:
    try:
        action()
    except Exception as exc:
        raise StepFailed(f"step failed: {name} ({type(exc).__name__})") from None


# --- the seed rows the demo uses -----------------------------------------------------------------
def _rows(path: Path) -> list[dict[str, Any]]:
    """The JSON objects of a seed file, one after another (whitespace, newlines included,
    between them is skipped)."""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    decoder = json.JSONDecoder()
    rows: list[dict[str, Any]] = []
    at = 0
    while True:
        while at < len(text) and text[at].isspace():
            at += 1
        if at >= len(text):
            return rows
        row, at = decoder.raw_decode(text, at)
        rows.append(row)


def logistics_rows(seed_dir: Path, buyers: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
    """Every shipment of every order of `buyers` (an order's status in list_orders comes from its
    logistics events, so the orders no demo case posts about count too), with its equipment and
    events; nothing of another buyer."""
    wanted = set(buyers)
    orders = {
        str(o["ref"]) for o in _rows(seed_dir / "orders.jsonl") if o.get("buyer_ref") in wanted
    }
    shipments = [s for s in _rows(seed_dir / "shipments.jsonl") if s.get("order_ref") in orders]
    refs = {str(s["ref"]) for s in shipments}
    return {
        "shipments": shipments,
        "equipment": [
            e for e in _rows(seed_dir / "equipment.jsonl") if e.get("shipment_ref") in refs
        ],
        "events": [e for e in _rows(seed_dir / "events.jsonl") if e.get("shipment_ref") in refs],
    }


def _canonical(rows: Iterable[Mapping[str, Any]]) -> list[str]:
    return sorted(json.dumps(r, sort_keys=True, separators=(",", ":")) for r in rows)


def _input_files(root: Path) -> list[Path]:
    globs = (
        "migrations/versions/*.py",
        "services/commerce-mcp/migrations/versions/*.py",
        "services/logistics-mock/migrations/versions/*.py",
        "kb/**/*",
        "packages/rag/src/rag/*.py",
        "evals/demo/cases.json",
        "scripts/users.py",
        "scripts/checkpoints_setup.py",
        "scripts/demo_db.py",
    )
    found = {p for g in globs for p in root.glob(g) if p.is_file() and "__pycache__" not in p.parts}
    return sorted(found)


def fingerprint(root: Path, seed_dir: Path) -> str:
    """sha256 over the template's inputs: the files above (path and content) and the seed rows
    the demo uses (the orders of the demo buyers, their lines, their logistics rows)."""
    digest = hashlib.sha256()
    for path in _input_files(root):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    buyers = set(DEMO_BUYERS)
    orders = [o for o in _rows(seed_dir / "orders.jsonl") if o.get("buyer_ref") in buyers]
    refs = {str(o["ref"]) for o in orders}
    lines = [x for x in _rows(seed_dir / "order_lines.jsonl") if x.get("order_ref") in refs]
    seed: dict[str, list[str]] = {"orders": _canonical(orders), "order_lines": _canonical(lines)}
    for key, rows in logistics_rows(seed_dir, DEMO_BUYERS).items():
        seed[key] = _canonical(rows)
    digest.update(json.dumps(seed, sort_keys=True).encode())
    return FINGERPRINT_PREFIX + digest.hexdigest()


# --- the template build --------------------------------------------------------------------------
TEMPLATE_SETUP = (
    "CREATE EXTENSION IF NOT EXISTS vector",
    f"CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION {OWNER}",
    "CREATE SCHEMA IF NOT EXISTS logistics AUTHORIZATION logistics",
    "CREATE SCHEMA IF NOT EXISTS mcp AUTHORIZATION mcp",
    "CREATE SCHEMA IF NOT EXISTS lg_checkpoints AUTHORIZATION app_worker",
    "REVOKE ALL ON SCHEMA lg_checkpoints FROM PUBLIC",
    "REVOKE CREATE ON SCHEMA public FROM mcp_app",
    "REVOKE CREATE ON SCHEMA public FROM app_worker",
    "REVOKE CREATE ON SCHEMA public FROM app_api",
)


def _write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


async def _load_logistics(store_url: str, directory: Path) -> None:
    from datetime import datetime

    from logistics_mock.load import load_dir
    from logistics_mock.simulate import advance
    from logistics_mock.store import SqlEventStore

    from common.db import create_engine, make_session_factory

    to = datetime.fromisoformat(SIM_CLOCK.replace("Z", "+00:00"))
    engine = create_engine(store_url)
    try:
        store = SqlEventStore(make_session_factory(engine))
        await load_dir(store, directory)
        now = await store.get_clock()
        # as POST /v1/sim/advance (logistics_mock.app) does it
        created = advance(await store.list_events(), now=now or to, to=to)
        await store.upsert_events(created)
        await store.set_clock(to)
    finally:
        await engine.dispose()


def create_accounts(env: Mapping[str, str]) -> None:
    for email, name, roles in DEMO_ACCOUNTS:
        create = [
            sys.executable, "scripts/users.py", "create", "--email", email,
            "--name", name, "--roles", roles,
        ]  # fmt: skip
        run_step(f"demo account {email}", create, env)


def build_template(ex: Executor, seed_dir: Path, *, template: str = TEMPLATE_DATABASE) -> None:
    target = checked_name(template)
    for sql in TEMPLATE_SETUP:
        ex.run(target, sql)
    apply_role_settings(ex, target)
    env = child_environment(os.environ, host_urls(), target)
    verify_databases(env, target)
    py = sys.executable
    alembic = [py, "-m", "alembic"]
    run_step("alembic upgrade (app)", [*alembic, "upgrade", "head"], env)
    logistics_ini = "services/logistics-mock/alembic.ini"
    mcp_ini = "services/commerce-mcp/alembic.ini"
    run_step("alembic upgrade (logistics)", [*alembic, "-c", logistics_ini, "upgrade", "head"], env)
    run_step("alembic upgrade (mcp)", [*alembic, "-c", mcp_ini, "upgrade", "head"], env)
    run_step("checkpoint tables", [py, "scripts/checkpoints_setup.py"], env)
    run_step("kb ingest", [py, "-m", "rag.ingest", "--kb-dir", "kb"], env)
    create_accounts(env)
    rows = logistics_rows(seed_dir, DEMO_BUYERS)
    with tempfile.TemporaryDirectory(prefix="demo-logistics-") as tmp:
        directory = Path(tmp)
        for name, kept in rows.items():
            _write_jsonl(directory / f"{name}.jsonl", kept)
        store_url = env["LOGISTICS_DATABASE_URL"]
        run_inline("logistics rows", lambda: asyncio.run(_load_logistics(store_url, directory)))


# --- command line --------------------------------------------------------------------------------
def _template(seed_dir: Path) -> int:
    ex = DockerPsql()
    fp = fingerprint(REPO, seed_dir)
    rebuilt = ensure_template(ex, lambda: build_template(ex, seed_dir), fp)
    state = "built" if rebuilt else "up to date (fingerprint unchanged)"
    print(f"demo_db: template {TEMPLATE_DATABASE} {state}")
    return 0


def _reset() -> int:
    ex = DockerPsql()
    if template_comment(ex, TEMPLATE_DATABASE) is None:
        print(f"demo_db: {TEMPLATE_DATABASE} is missing or unfinished: run the template step")
        return 2
    reset(ex)
    print(f"demo_db: {DEMO_DATABASE} recreated from {TEMPLATE_DATABASE}")
    return 0


def _run(command: Sequence[str]) -> int:
    argv = list(command[1:] if command and command[0] == "--" else command)
    if not argv:
        print("demo_db run: give the command after --", file=sys.stderr)
        return 2
    env = child_environment(os.environ, host_urls(), DEMO_DATABASE)
    verify_databases(env, DEMO_DATABASE)
    # Ctrl+C reaches the command too, and the command answers it: this process only waits for it
    # (a handler, unlike SIG_IGN, is not inherited by the command).
    before = signal.signal(signal.SIGINT, lambda *_: None)
    try:
        return subprocess.run(argv, env=env, check=False).returncode  # noqa: S603
    finally:
        signal.signal(signal.SIGINT, before)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python scripts/demo_db.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    t = sub.add_parser("template", help=f"build {TEMPLATE_DATABASE} when missing or stale")
    t.add_argument("--seed-dir", type=Path, default=SEED_DIR)
    sub.add_parser("reset", help=f"recreate {DEMO_DATABASE} from {TEMPLATE_DATABASE}")
    r = sub.add_parser(
        "run", help=f"run a command on {DEMO_DATABASE}: demo_db.py run -- command [args]"
    )
    r.add_argument("cmd", nargs=argparse.REMAINDER, help="the command to run, after --")
    args = parser.parse_args(argv)
    try:
        if args.command == "template":
            return _template(args.seed_dir)
        if args.command == "reset":
            return _reset()
        return _run(args.cmd)
    except StepFailed as exc:
        print(f"demo_db: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
