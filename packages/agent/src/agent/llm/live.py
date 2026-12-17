"""The only module that builds a real model client (M3.7; owner decisions "budget" and D).

Used by `evals.run --record` (`make test-live`) alone, always wrapped in a recording
`CassetteChatModel` behind the cost ledger. No runtime mode reaches this module: the worker can
only replay. The API key is the owner's to place (`ANTHROPIC_API_KEY`, read through
`common.config`); without it the build stops and says so.
"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models import BaseChatModel

from agent.llm.router import ModelRole
from common.config import Settings

LIVE_TIMEOUT_SECONDS = 60.0


class LiveKeyMissing(Exception):
    """`ANTHROPIC_API_KEY` is not set."""


def build_live_model(settings: Settings, *, role: ModelRole, max_tokens: int) -> BaseChatModel:
    key = settings.anthropic_api_key
    if key is None or not key.get_secret_value():
        raise LiveKeyMissing(
            "ANTHROPIC_API_KEY is not set: the owner places it in .env; only `make test-live` "
            "uses it"
        )
    from langchain_anthropic import ChatAnthropic

    # Parameter names checked against the installed langchain-anthropic 1.9.1 (2026-12-16).
    # max_retries=0: one ledger reservation covers exactly one request. No sampling parameter
    # is sent (non-default values are rejected by the API).
    # Thinking (owner ruling 2, 2026-12-17): disabled for the "fast" role. Its calls are short
    # structured-output tasks (classify, translate, describe) and every thinking token is
    # billed as an output token. Effort is not set: the fast model accepts disabled thinking at
    # its default effort. The "reasoning" role stays at the model's default; thinking tokens
    # count toward max_tokens, so the reservation (input estimate + max_tokens) bounds the cost.
    model = settings.model_fast if role == "fast" else settings.model_reasoning
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "api_key": key,
        "timeout": LIVE_TIMEOUT_SECONDS,
        "max_retries": 0,
    }
    if role == "fast":
        params["thinking"] = {"type": "disabled"}
    return ChatAnthropic(**params)


__all__ = ["LiveKeyMissing", "build_live_model"]
