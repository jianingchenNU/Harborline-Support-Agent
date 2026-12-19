"""Create or upgrade the LangGraph checkpoint tables in schema `lg_checkpoints` (M5.1a).

Run by `make migrate` after the Alembic migrations:
`uv run --frozen python scripts/checkpoints_setup.py`. Connects as the worker role `app_worker`
through `CHECKPOINT_DATABASE_URL` (plain `postgresql://`, psycopg; environment or .env) and runs
`AsyncPostgresSaver.setup()` with autocommit (its indexes are built CONCURRENTLY) and
`search_path=lg_checkpoints`, so the tables land in that schema and nowhere else. Idempotent:
the saver records its own migration versions (`checkpoint_migrations`) and keeps every row.

Owner ruling C (2026-12-18): "Checkpoints hold email text and tool results. Schema
lg_checkpoints is readable and writable by the worker role only; mcp_app has no access (test)."
pg-bootstrap creates the schema with AUTHORIZATION app_worker and revokes it from PUBLIC; this
script grants nothing. The DSN is never printed.
"""

from __future__ import annotations

import asyncio
import sys

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.conninfo import make_conninfo
from psycopg.errors import Error as PsycopgError
from psycopg.rows import DictRow, dict_row

from common.config import get_settings

SCHEMA = "lg_checkpoints"


async def setup(dsn: str) -> None:
    """Create/upgrade the checkpoint tables in `lg_checkpoints` (psycopg DSN of app_worker)."""
    conninfo = make_conninfo(dsn, options=f"-csearch_path={SCHEMA}")
    conn = await AsyncConnection[DictRow].connect(
        conninfo, autocommit=True, prepare_threshold=0, row_factory=dict_row
    )
    async with conn:
        await AsyncPostgresSaver(conn).setup()


def main() -> int:
    secret = get_settings().checkpoint_database_url
    if secret is None:
        print(
            "checkpoints_setup: CHECKPOINT_DATABASE_URL is not set (run make env, make up)",
            file=sys.stderr,
        )
        return 2
    try:
        asyncio.run(setup(secret.get_secret_value()))
    except PsycopgError as exc:
        # Only the error class and SQLSTATE: a driver message may quote the connection string.
        print(
            f"checkpoints_setup: failed ({type(exc).__name__}, sqlstate {exc.sqlstate});"
            " is pg-bootstrap applied (role app_worker, schema lg_checkpoints)?",
            file=sys.stderr,
        )
        return 1
    print(f"checkpoints_setup: schema {SCHEMA} ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
