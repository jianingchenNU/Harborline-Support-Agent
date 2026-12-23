"""Shared fixtures for the integration tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from fakes.intake_env import IntakeEnv
from fakes.migration_db import migration_db  # noqa: F401  (fixture: migration round trips)


@pytest.fixture
async def intake() -> AsyncIterator[IntakeEnv]:
    """Email intake environment on the dev Postgres, rolled back at teardown (fakes/intake_env)."""
    env = await IntakeEnv.open()
    try:
        yield env
    finally:
        await env.close()


@pytest.fixture
async def intake_api() -> AsyncIterator[IntakeEnv]:
    """The same environment on the `app_api` connection (T-ROLE-2): webhook-only tests."""
    env = await IntakeEnv.open(role="api")
    try:
        yield env
    finally:
        await env.close()
