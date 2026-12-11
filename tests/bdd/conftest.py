"""pytest-bdd wiring. Each phase binds its feature files with `scenarios(...)` in its own
module; step definitions use `fake_model` (no real LLM) and, from M1, the FakeErpAdapter."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from fakes.fake_chat_model import FakeChatModel


@pytest.fixture
def fake_model() -> Callable[[str], FakeChatModel]:
    """Factory: `fake_model("fixture_name")` replays tests/fixtures/llm/fixture_name.json."""
    return FakeChatModel.from_fixture
