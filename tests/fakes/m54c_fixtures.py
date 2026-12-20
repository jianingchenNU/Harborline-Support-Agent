"""pytest fixtures of the M5.4c tests (import them into a test module)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from fakes.m54b_env import SigningKeys
from fakes.m54b_fixtures import signing_keys  # noqa: F401  (pytest fixture)
from fakes.m54c_env import World


@pytest.fixture
async def world(tmp_path: Path, signing_keys: SigningKeys) -> AsyncIterator[World]:  # noqa: F811
    w = await World.open(tmp_path, signing_keys)
    try:
        yield w
    finally:
        await w.close()
