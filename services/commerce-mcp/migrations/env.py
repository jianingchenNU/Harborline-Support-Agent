"""Alembic environment (async, schema `mcp`; never touches the app's or logistics' schemas)."""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from commerce_mcp.db import MCP_SCHEMA, metadata
from common.config import get_settings

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = metadata


def _url() -> str:
    # The schema owner `mcp` runs the migrations; the runtime role `mcp_app` cannot (G12).
    url = get_settings().mcp_migrate_database_url
    if url is None:
        raise RuntimeError("MCP_MIGRATE_DATABASE_URL is not set (run make env)")
    return url.get_secret_value()


def _include_name(name: str | None, type_: str, parent_names: object) -> bool:
    # Only our schema. It is created by infra/postgres/bootstrap.sql (owner `mcp`); the role has
    # no CREATE on the database, so this env never creates schemas.
    if type_ == "schema":
        return name == MCP_SCHEMA
    return True


def _configure(connection: Connection | None = None, url: str | None = None) -> None:
    context.configure(
        connection=connection,
        url=url,
        target_metadata=target_metadata,
        version_table_schema=MCP_SCHEMA,
        include_schemas=True,
        include_name=_include_name,
        compare_type=True,
    )


def run_migrations_offline() -> None:
    _configure(url=_url())
    with context.begin_transaction():
        context.run_migrations()


def _run_sync(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    # The `mcp` role's search_path is `mcp` (bootstrap.sql); connect with search_path=public so
    # reflection names the schema explicitly, as the models do (see the logistics-mock env).
    engine = create_async_engine(
        _url(), connect_args={"server_settings": {"search_path": "public"}}
    )
    async with engine.connect() as connection:
        await connection.run_sync(_run_sync)
        await connection.commit()
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
