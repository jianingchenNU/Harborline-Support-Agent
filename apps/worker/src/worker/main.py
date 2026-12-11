"""arq worker definition. Run with `python -m worker`. Graph jobs arrive in M5."""

from __future__ import annotations

from typing import Any, ClassVar

from arq.connections import RedisSettings

from common.config import get_settings


def build_redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(get_settings().valkey_url.get_secret_value())


async def ping(ctx: dict[str, Any]) -> str:
    """Smoke-test job: proves enqueue → run → result through Valkey."""
    return "pong"


class WorkerSettings:
    functions: ClassVar[list[Any]] = [ping]
    health_check_interval: ClassVar[int] = 30  # seconds; `python -m worker --check` reads it
    # redis_settings is injected at start-up (worker.__main__) so importing needs no config.
