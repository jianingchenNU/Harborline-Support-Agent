"""Shared fixtures for the integration tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from fakes.intake_env import IntakeEnv


@pytest.fixture
async def intake() -> AsyncIterator[IntakeEnv]:
    """Email intake environment on the dev Postgres, rolled back at teardown (fakes/intake_env)."""
    env = await IntakeEnv.open()
    try:
        yield env
    finally:
        await env.close()
