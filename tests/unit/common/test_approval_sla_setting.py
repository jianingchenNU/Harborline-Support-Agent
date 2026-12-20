"""M5.6: the SLA cron is off unless enabled. The running worker container would run the cron on
the wall clock against the dev database and act on test rows during `make check`.

Interface: `common.config.Settings.approval_sla_cron_enabled: bool = False` (env
APPROVAL_SLA_CRON_ENABLED); compose passes `${APPROVAL_SLA_CRON_ENABLED:-false}` to the worker
only; `.env.example` documents the variable, commented out.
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
    monkeypatch.delenv("APPROVAL_SLA_CRON_ENABLED", raising=False)
    assert make().approval_sla_cron_enabled is False


@pytest.mark.parametrize(("raw", "expected"), [("true", True), ("1", True), ("false", False)])
def test_the_environment_turns_it_on(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool
) -> None:
    monkeypatch.setenv("APPROVAL_SLA_CRON_ENABLED", raw)
    assert make().approval_sla_cron_enabled is expected


def test_compose_passes_it_to_the_worker_with_default_false() -> None:
    services = yaml.safe_load((REPO / "infra" / "compose.dev.yml").read_text("utf-8"))["services"]
    assert services["worker"]["environment"]["APPROVAL_SLA_CRON_ENABLED"] == (
        "${APPROVAL_SLA_CRON_ENABLED:-false}"
    )
    for name, service in services.items():
        if name != "worker":
            assert "APPROVAL_SLA_CRON_ENABLED" not in (service.get("environment") or {}), name


def test_env_example_documents_it_commented_out() -> None:
    lines = (REPO / ".env.example").read_text("utf-8").splitlines()
    assert [ln for ln in lines if ln.startswith("APPROVAL_SLA_CRON_ENABLED")] == []
    assert any(ln.lstrip().startswith("# APPROVAL_SLA_CRON_ENABLED=") for ln in lines)
