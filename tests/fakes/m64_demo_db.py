# ruff: noqa: PT018
"""Fixtures for `scripts/demo_db.py` (M6.4, owner ruling 2026-12-21: `make demo` runs on its own
database). The script is loaded by path (it is not a package); a missing file FAILS the test with
the reason, it never skips."""

from __future__ import annotations

import importlib.util
import re
from types import ModuleType

from fakes.m64_env import REPO

SCRIPT = REPO / "scripts" / "demo_db.py"
BOOTSTRAP = REPO / "infra" / "postgres" / "bootstrap.sql"
DEMO = "harborline_demo"
TEMPLATE = "harborline_demo_template"


def demo_db() -> ModuleType:
    assert SCRIPT.exists(), "scripts/demo_db.py does not exist (M6.4: make demo's own database)"
    spec = importlib.util.spec_from_file_location("_demo_db_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeExecutor:
    """The superuser seam: `run(database, sql)` (one statement) and `scalar(database, sql)`.
    It records every call; `scalar` answers with the stored comment of the template database
    (None when it has none) and `COMMENT ON DATABASE <name> IS '<text>'` updates that state."""

    def __init__(self, comment: str | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.comment = comment

    def run(self, database: str, sql: str) -> None:
        self.calls.append((database, sql))
        m = re.search(r"comment\s+on\s+database\s+\"?(\w+)\"?\s+is\s+'([^']*)'", sql, re.I)
        if m and m.group(1) == TEMPLATE:
            self.comment = m.group(2)
        if re.search(r"drop\s+database", sql, re.I) and TEMPLATE in sql:
            self.comment = None

    def scalar(self, database: str, sql: str) -> str | None:
        self.calls.append((database, sql))
        return self.comment

    def statements(self) -> list[str]:
        return [normal(sql) for _db, sql in self.calls]


def normal(sql: str) -> str:
    """One line, lower case, identifier quotes removed."""
    return re.sub(r"\s+", " ", sql.replace('"', "")).strip().lower()


def bootstrap_connect_roles() -> list[str]:
    """The roles bootstrap.sql lets connect to the dev database (the source of truth)."""
    text = BOOTSTRAP.read_text(encoding="utf-8")
    return sorted(set(re.findall(r"GRANT CONNECT ON DATABASE harborline TO (\w+);", text)))


def bootstrap_role_settings() -> list[tuple[str, str]]:
    text = BOOTSTRAP.read_text(encoding="utf-8")
    return sorted(
        re.findall(r"ALTER ROLE (\w+) IN DATABASE harborline SET search_path = (\w+);", text)
    )
