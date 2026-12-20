"""SOP dev tuning 2: the live client of a gather call runs with the model's thinking-off form.

Researcher, verified 2026-12-20: without a thinking field Sonnet 5.5 thinks; `disabled` and
`enabled` are rejected (400); the off-equivalent is {"type":"between_tools"}. Haiku 5.5 takes
{"type":"disabled"}. The "reasoning" role elsewhere keeps its default thinking, so thinking off
is per use, not a change to the role.

Interface fixed for the implementer:
- `agent.llm.live.build_live_model(settings, *, role, max_tokens, thinking_off=False)`: with
  `thinking_off=True` the client's `thinking` is `agent.llm.capabilities.thinking_off_param(
  <the role's model id>)`; an unknown model id raises `UnknownModelCapabilities` before any
  client is built. Without it: as today ("fast" disabled, "reasoning" no `thinking` key);
- `agent.llm.live.live_model_factory(settings, max_tokens=...)` returns `build(role, *,
  thinking_off=False)`;
- `ModelRouter.get(role, *, thinking_off=False)` and `ModelRouter.model_id(role) -> str`
  (`StaticModelRouter(models, model_ids=None)`: ids default to the Settings defaults,
  fast = claude-haiku-5-5, reasoning = claude-sonnet-5-5). The live router passes
  `thinking_off` to the factory and keeps a client per (role, thinking_off), so a gather call
  never shares a client with another use of the role. No request leaves the process here.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from pydantic import SecretStr

from agent.llm import live
from agent.llm.router import StaticModelRouter
from common.config import Settings


class _Lazy:
    """The module under test, imported on first use (so a missing module fails each test)."""

    def __getattr__(self, name: str) -> Any:
        return getattr(importlib.import_module("agent.llm.capabilities"), name)


caps: Any = _Lazy()


def settings(**over: Any) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        anthropic_api_key=SecretStr("test-not-a-key"),
        **over,
    )


def payload_of(model: Any) -> dict[str, Any]:
    return dict(model._get_request_payload([("human", "hi")]))  # pyright: ignore[reportPrivateUsage]


def test_gather_on_sonnet_sends_between_tools_and_never_disabled() -> None:
    model = live.build_live_model(settings(), role="reasoning", max_tokens=512, thinking_off=True)
    assert payload_of(model)["thinking"] == {"type": "between_tools"}


def test_gather_on_haiku_sends_disabled() -> None:
    model = live.build_live_model(settings(), role="fast", max_tokens=512, thinking_off=True)
    assert payload_of(model)["thinking"] == {"type": "disabled"}


def test_the_role_follows_the_configured_model_id_not_the_role_name() -> None:
    s = settings(model_reasoning="claude-haiku-5-5")
    model = live.build_live_model(s, role="reasoning", max_tokens=512, thinking_off=True)
    assert payload_of(model)["thinking"] == {"type": "disabled"}


def test_the_reasoning_role_keeps_its_default_thinking_everywhere_else() -> None:
    model = live.build_live_model(settings(), role="reasoning", max_tokens=512)
    assert "thinking" not in payload_of(model)
    fast = live.build_live_model(settings(), role="fast", max_tokens=512)
    assert payload_of(fast)["thinking"] == {"type": "disabled"}


def test_an_unknown_model_id_with_thinking_off_refuses_to_build() -> None:
    s = settings(model_reasoning="claude-future-9")
    with pytest.raises(caps.UnknownModelCapabilities):
        live.build_live_model(s, role="reasoning", max_tokens=512, thinking_off=True)


def test_the_factory_builds_the_gather_variant_on_request() -> None:
    build: Any = live.live_model_factory(settings(), max_tokens=512)
    assert payload_of(build("reasoning", thinking_off=True))["thinking"] == {
        "type": "between_tools"
    }
    assert "thinking" not in payload_of(build("reasoning"))


def test_the_static_router_reports_model_ids_and_accepts_thinking_off() -> None:
    sentinel: Any = object()
    router = StaticModelRouter({"fast": sentinel, "reasoning": sentinel})
    assert router.model_id("fast") == "claude-haiku-5-5"
    assert router.model_id("reasoning") == "claude-sonnet-5-5"
    assert router.get("reasoning", thinking_off=True) is sentinel
    custom = StaticModelRouter(
        {"fast": sentinel, "reasoning": sentinel}, model_ids={"reasoning": "claude-haiku-5-5"}
    )
    assert custom.model_id("reasoning") == "claude-haiku-5-5"
