"""Model router (M3.2): static mapping for tests, `Unavailable` until the real binding (M3.7)."""

from __future__ import annotations

from typing import Any

import pytest

from common.errors import Unavailable
from fakes.agent_api import agent_module
from fakes.fake_chat_model import FakeChatModel

router: Any = agent_module("llm.router")


def test_static_router_returns_the_model_of_the_role() -> None:
    fast, reasoning = FakeChatModel(responses=[]), FakeChatModel(responses=[])
    r = router.StaticModelRouter({"fast": fast, "reasoning": reasoning})
    assert r.get("fast") is fast
    assert r.get("reasoning") is reasoning


def test_unavailable_router_raises_unavailable_for_every_role() -> None:
    r = router.UnavailableModelRouter()
    for role in ("fast", "reasoning"):
        with pytest.raises(Unavailable):
            r.get(role)
