"""Async SQLAlchemy engine/session helpers. Sessions run in UTC."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine as _create_async_engine
from sqlalchemy.orm import DeclarativeBase

APP_SCHEMA = "app"

# Deterministic constraint names so Alembic autogenerate/check is stable.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base for tables in schema `app` (plan §10)."""

    metadata = MetaData(schema=APP_SCHEMA, naming_convention=NAMING_CONVENTION)


def create_engine(url: str, *, hide_parameters: bool = False) -> AsyncEngine:
    """`hide_parameters=True` (the API's engine, m5b-plan §9) keeps bind parameters out of
    SQLAlchemy's logs and `StatementError` texts."""
    return _create_async_engine(
        url,
        pool_pre_ping=True,
        hide_parameters=hide_parameters,
        connect_args={"server_settings": {"timezone": "UTC"}},
    )


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession]:
    """One transaction: commit on success, roll back and re-raise on error."""
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


__all__ = ["APP_SCHEMA", "Base", "create_engine", "make_session_factory", "session_scope"]
