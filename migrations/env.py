"""Alembic environment (async, schema `app`)."""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import text
from sqlalchemy.engine import Connection

from common.approvals import models as approval_models
from common.config import get_settings
from common.db import APP_SCHEMA, Base, create_engine
from common.tickets import models as ticket_models
from rag import models as kb_models

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Importing the model modules registers their tables on Base.metadata (autogenerate / check).
MODEL_MODULES = (ticket_models, kb_models, approval_models)
target_metadata = Base.metadata


def _include_name(name: str | None, type_: str, parent_names: object) -> bool:
    # Only manage our schema; LangGraph checkpoint tables and other schemas are not ours.
    if type_ == "schema":
        return name == APP_SCHEMA
    return True


def _configure(connection: Connection | None = None, url: str | None = None) -> None:
    context.configure(
        connection=connection,
        url=url,
        target_metadata=target_metadata,
        version_table_schema=APP_SCHEMA,
        include_schemas=True,
        include_name=_include_name,
        compare_type=True,
    )


def run_migrations_offline() -> None:
    _configure(url=get_settings().database_url.get_secret_value())
    with context.begin_transaction():
        context.run_migrations()


def _run_sync(connection: Connection) -> None:
    connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {APP_SCHEMA}"))
    # The dev role `app` has search_path "$user", public, so `app` would be the connection's
    # default schema; Alembic reports the default schema as None, which hides it from
    # `_include_name` and makes autogenerate/check miss every table of `app`. Compare with
    # `public` as the default so `app` is always an explicit, named schema.
    connection.execute(text("SET search_path TO public"))
    connection.dialect.default_schema_name = "public"
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_engine(get_settings().database_url.get_secret_value())
    async with engine.connect() as connection:
        await connection.run_sync(_run_sync)
        await connection.commit()
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
