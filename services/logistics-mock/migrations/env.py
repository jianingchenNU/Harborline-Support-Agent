"""Alembic environment (async, schema `logistics`; never touches the app's schema)."""

import asyncio
from logging.config import fileConfig

from alembic import context
from logistics_mock.config import get_settings
from logistics_mock.db import LOGISTICS_SCHEMA, LogisticsBase
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = LogisticsBase.metadata


def _include_name(name: str | None, type_: str, parent_names: object) -> bool:
    # Only our schema. It is created by infra/postgres/bootstrap.sql (owner `logistics`); the
    # role has no CREATE on the database, so this env never creates schemas.
    if type_ == "schema":
        return name == LOGISTICS_SCHEMA
    return True


def _configure(connection: Connection | None = None, url: str | None = None) -> None:
    context.configure(
        connection=connection,
        url=url,
        target_metadata=target_metadata,
        version_table_schema=LOGISTICS_SCHEMA,
        include_schemas=True,
        include_name=_include_name,
        compare_type=True,
    )


def run_migrations_offline() -> None:
    _configure(url=get_settings().database_url.get_secret_value())
    with context.begin_transaction():
        context.run_migrations()


def _run_sync(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    # The `logistics` role's search_path is `logistics` (infra/postgres/bootstrap.sql), which
    # would make it the default schema: Alembic then reflects our tables as schema None (filtered
    # by `_include_name`) and `alembic check` reports every table as missing. Connect with
    # search_path=public so reflection names the schema explicitly, as the models do.
    engine = create_async_engine(
        get_settings().database_url.get_secret_value(),
        connect_args={"server_settings": {"search_path": "public"}},
    )
    async with engine.connect() as connection:
        await connection.run_sync(_run_sync)
        await connection.commit()
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
