# ruff: noqa: E501
"""Owner rule 2026-12-21: no test deletes or changes dev-database rows it did not create.

Static, over every test and fake. A DELETE / TRUNCATE / DROP on an `app.` object (and `DROP
SCHEMA app`) in a test is allowed only when it is one of:
- own ids: the statement is filtered by a bound parameter (`WHERE id = :t`, `ANY(:ids)`, a unique
  prefix), so it touches the rows the test created;
- rolled back or refused: the file runs it on `fakes.m54a_pg.rolled_back` (or a connection-level
  transaction that is always rolled back, or a role that must be refused) -- listed in
  ROLLED_BACK_OR_REFUSED with the reason;
- the migration database, through the `migration_db` fixture.
Anything else (an unfiltered DELETE, a TRUNCATE, a DROP) in any other file fails here. The SLA cron
and the sweeper act on EVERY due row of the database they run on: their worlds run on
the migration database of their pytest worker, never on the dev database.
"""

from __future__ import annotations

import re
from pathlib import Path

from fakes.llm_api import REPO

DESTRUCTIVE = re.compile(
    r"""(?ix)
    \b(DELETE\s+FROM\s+(?:app|mcp|logistics|lg_checkpoints)\.\w+
      |TRUNCATE\s+(?:TABLE\s+)?(?:app|mcp|logistics|lg_checkpoints)\.\w+
      |DROP\s+(?:TABLE|VIEW|SCHEMA|INDEX|CONSTRAINT)\s+(?:IF\s+EXISTS\s+)?(?:app|mcp|logistics)\b[.\w]*
      |ALTER\s+TABLE\s+(?:app|mcp)\.\w+\s+(?:DISABLE|DROP|ADD))
    """
)
OWN_IDS = re.compile(r"(?is)\bWHERE\b.*?(?::\w+|ANY\(|\bLIKE\b)")

# file -> why its destructive statements cannot change foreign rows
ROLLED_BACK_OR_REFUSED = {
    "tests/integration/test_m54a_roles_pg.py": (
        "every statement runs on rolled_back(role) and is refused or undone"
    ),
    "tests/integration/test_m61_migration_pg.py": "privilege listings, no statement is run",
    "tests/integration/test_m7b3_migration_pg.py": (
        "rolled_back(role) only, every destructive statement is refused"
    ),
    "tests/integration/test_photo_evidence_view.py": "rolled-back transaction; refused statements",
    "tests/integration/test_photo_evidence_reader_pg.py": "an injection string passed as DATA to a reader",
    "tests/integration/test_kb_retrieval.py": "an injection string passed as DATA to a query",
    "tests/unit/rag/test_rrf.py": "an injection string passed as DATA",
    "tests/integration/test_checkpoint_storage_pg.py": (
        "rolled_back(...) or a statement the worker role must be refused"
    ),
    "tests/integration/test_tickets_pg.py": (
        "the fixture's outer transaction is rolled back; statements are refused"
    ),
    "tests/integration/test_mcp_store_pg.py": "statements the runtime role must be refused",
    "tests/fakes/kb_pg.py": ("inside a connection-level transaction rolled back by the caller"),
    "tests/integration/test_kb_ingest.py": (
        "inside a connection-level transaction rolled back by the caller"
    ),
    "tests/fakes/m61_env.py": ("through IntakeEnv's rolled-back transaction (savepoint commits)"),
}
SELF = {
    "tests/unit/test_m65_suite_never_changes_foreign_rows.py",
    "tests/unit/test_m65_migration_database_infra.py",
    "tests/fakes/migration_db.py",
    "tests/fakes/migrations_txn.py",
    "tests/unit/tooling/test_m54a_static.py",
    "tests/unit/tooling/test_checkpoint_storage_static.py",
    "tests/unit/evals/test_m64_demo.py",
}


def test_every_destructive_statement_in_the_tests_is_own_ids_rolled_back_or_refused() -> None:
    offenders: list[str] = []
    for path in sorted((REPO / "tests").rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        if rel in SELF or rel in ROLLED_BACK_OR_REFUSED:
            continue
        text = path.read_text(encoding="utf-8")
        for m in DESTRUCTIVE.finditer(text):
            window = text[m.start() : m.start() + 260].split("await", 1)[0]  # the statement
            if not OWN_IDS.search(window):
                line = text.count("\n", 0, m.start()) + 1
                offenders.append(f"{rel}:{line}: {m.group(0)[:70]}")
    assert offenders == [], "use own ids, a rolled-back transaction or the migration database"


def test_the_allowlisted_files_still_exist_and_still_have_a_reason() -> None:
    for rel, reason in ROLLED_BACK_OR_REFUSED.items():
        assert (REPO / rel).is_file(), rel
        assert reason.strip(), rel


def test_a_file_in_the_allowlist_never_commits_a_global_delete() -> None:
    """Allowlisted files that open their own connections must never use `.begin()` / autocommit
    around an unfiltered destructive statement (they would commit it)."""
    for rel in ROLLED_BACK_OR_REFUSED:
        text = (REPO / rel).read_text(encoding="utf-8")
        for m in re.finditer(r"(?:engine|eng)\.begin\(\)", text):
            window = text[m.start() : m.start() + 400]
            assert not DESTRUCTIVE.search(window) or OWN_IDS.search(window), (rel, window[:60])


def test_the_sla_cron_and_the_sweeper_worlds_run_on_the_migration_database() -> None:
    source = (REPO / "tests" / "fakes" / "m56_env.py").read_text(encoding="utf-8")
    body = source[source.index("def open(cls) -> SlaWorld") :]
    body = body[: body.index("async def close")]
    assert "mdb.acquire()" in body
    assert "pg.owner_engine()" not in body
    assert "make_worker_engine()" not in body
    assert (
        Path(REPO / "tests" / "fakes" / "m57_env.py")
        .read_text(encoding="utf-8")
        .count("SlaWorld.open()")
        == 1
    ), "the sweeper world is built on the SLA world"
