"""M5.7: the sweeper is off unless enabled. The running worker container would run the cron on the
wall clock against the dev database and re-enqueue test rows during `make check`.

Interface: `common.config.Settings.sweeper_enabled: bool = False` (env SWEEPER_ENABLED); compose
passes `${SWEEPER_ENABLED:-false}` to the worker only; `.env.example` documents the variable,
commented out (the pattern of APPROVAL_SLA_CRON_ENABLED, M5.6).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from common.config import Settings

REPO = Path(__file__).resolve().parents[3]
BASE: dict[str, Any] = {
    "database_url": "postgresql+asyncpg://u:p@h:5432/d",
    "valkey_url": "redis://h:6379/1",
}


def make(**extra: Any) -> Settings:
    return Settings(_env_file=None, **BASE, **extra)  # pyright: ignore[reportCallIssue]


def test_the_setting_defaults_to_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SWEEPER_ENABLED", raising=False)
    assert make().model_dump()["sweeper_enabled"] is False


@pytest.mark.parametrize(("raw", "expected"), [("true", True), ("1", True), ("false", False)])
def test_the_environment_turns_it_on(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool
) -> None:
    monkeypatch.setenv("SWEEPER_ENABLED", raw)
    assert make().model_dump()["sweeper_enabled"] is expected


def test_compose_passes_it_to_the_worker_with_default_false() -> None:
    services = yaml.safe_load((REPO / "infra" / "compose.dev.yml").read_text("utf-8"))["services"]
    assert services["worker"]["environment"]["SWEEPER_ENABLED"] == "${SWEEPER_ENABLED:-false}"
    for name, service in services.items():
        if name != "worker":
            assert "SWEEPER_ENABLED" not in (service.get("environment") or {}), name


def test_env_example_documents_it_commented_out() -> None:
    lines = (REPO / ".env.example").read_text("utf-8").splitlines()
    assert [ln for ln in lines if ln.startswith("SWEEPER_ENABLED")] == []
    assert any(ln.lstrip().startswith("# SWEEPER_ENABLED=") for ln in lines)
