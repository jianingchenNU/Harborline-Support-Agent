"""Recreating the demo database from its template (M6.4): the one place that removes a database.
Used by `scripts/demo_db.py` on a developer's machine and by the hourly reset of the public demo
(`worker.public_reset`). Only the two names below are ever created or removed (`checked_name`,
applied inside every function that issues such a statement, before any SQL).
"""

from __future__ import annotations

import re
from typing import Protocol

from common.clock import DEMO_DATABASE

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


class Executor(Protocol):
    def run(self, database: str, sql: str) -> None: ...
    def scalar(self, database: str, sql: str) -> str | None: ...


# --- the name guard ------------------------------------------------------------------------------
def checked_name(name: str, allowed: frozenset[str] = ALLOWED) -> str:
    """`name` when it is one of the allowed demo databases; ValueError before any SQL otherwise."""
    if not isinstance(name, str) or name not in allowed or not _FAMILY.fullmatch(name):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError(f"not a demo database name: {name!r}")
    return name


def quoted(name: str) -> str:
    return f'"{name}"'  # a checked name is [a-z0-9_] only


def drop_database(ex: Executor, name: str, *, allowed: frozenset[str] = ALLOWED) -> None:
    """The only removal in this file: a demo database, with its open sessions ended."""
    target = checked_name(name, allowed)
    ex.run(MAINTENANCE_DATABASE, f"DROP DATABASE IF EXISTS {quoted(target)} WITH (FORCE)")


def create_database(
    ex: Executor, name: str, *, template: str | None = None, allowed: frozenset[str] = ALLOWED
) -> None:
    target = checked_name(name, allowed)
    source = "template0" if template is None else quoted(checked_name(template, allowed))
    if template is not None and template == target:
        raise ValueError("a database cannot be its own template")
    ex.run(
        MAINTENANCE_DATABASE,
        f"CREATE DATABASE {quoted(target)} OWNER {OWNER} ENCODING 'UTF8' TEMPLATE {source}",
    )


def apply_role_settings(ex: Executor, name: str, *, allowed: frozenset[str] = ALLOWED) -> None:
    """Per-database search paths and CONNECT grants, as bootstrap.sql gives the dev database."""
    target = checked_name(name, allowed)
    for role, schema in SEARCH_PATHS:
        ex.run(
            MAINTENANCE_DATABASE,
            f"ALTER ROLE {role} IN DATABASE {quoted(target)} SET search_path = {schema}",
        )
    for role in CONNECT_ROLES:
        ex.run(MAINTENANCE_DATABASE, f"GRANT CONNECT ON DATABASE {quoted(target)} TO {role}")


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


__all__ = [
    "ALLOWED",
    "CONNECT_ROLES",
    "DEMO_DATABASE",
    "MAINTENANCE_DATABASE",
    "OWNER",
    "SEARCH_PATHS",
    "TEMPLATE_DATABASE",
    "Executor",
    "apply_role_settings",
    "checked_name",
    "create_database",
    "drop_database",
    "quoted",
    "reset",
    "template_comment",
]
