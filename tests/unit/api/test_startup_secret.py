"""The API refuses to start without a webhook secret of at least 32 bytes (owner decision E)."""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import pytest

from fakes.intake_env import make_settings

REPO_ROOT = Path(__file__).resolve().parents[3]


def _app_module() -> Any:
    return importlib.import_module("api.app")


def _create(secret: str | None) -> Any:
    return _app_module().create_app(make_settings(secret), checks={})


def test_startup_error_is_a_runtime_error() -> None:
    assert issubclass(_app_module().StartupError, RuntimeError)


@pytest.mark.parametrize(
    "secret",
    [
        pytest.param(None, id="unset"),
        pytest.param("", id="empty"),
        pytest.param("x", id="one-byte"),
        pytest.param("a" * 31, id="31-bytes"),
        # 16 characters but 31 bytes in UTF-8: the check counts bytes, not characters
        pytest.param("é" * 15 + "a", id="31-bytes-multibyte"),
    ],
)
def test_too_short_or_missing_secret_refuses_to_start(secret: str | None) -> None:
    with pytest.raises(_app_module().StartupError) as err:
        _create(secret)
    text = str(err.value)
    assert "EMAIL_WEBHOOK_SECRET" in text
    if secret:
        assert secret not in text


@pytest.mark.parametrize("secret", ["a" * 32, "é" * 16, "a" * 64])
def test_secret_of_32_bytes_or_more_is_accepted(secret: str) -> None:
    assert _create(secret) is not None


# --- no default value anywhere ------------------------------------------------------------
def test_settings_have_no_default_for_the_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EMAIL_WEBHOOK_SECRET", raising=False)
    from common.config import Settings

    s = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@h/db",
        valkey_url="redis://h:6379/1",
    )
    assert getattr(s, "email_webhook_secret", "MISSING") is None


def test_env_example_names_the_key_with_an_empty_value() -> None:
    lines = (REPO_ROOT / ".env.example").read_text().splitlines()
    assert "EMAIL_WEBHOOK_SECRET=" in lines  # a line exactly, no value, no comment, no space
    assert [ln for ln in lines if ln.startswith("EMAIL_WEBHOOK_SECRET")] == [
        "EMAIL_WEBHOOK_SECRET="
    ]


def test_compose_passes_the_secret_to_the_api_without_a_default() -> None:
    import yaml

    compose = yaml.safe_load((REPO_ROOT / "infra" / "compose.dev.yml").read_text())
    env = compose["services"]["api"]["environment"]
    assert "EMAIL_WEBHOOK_SECRET" in env
    value = str(env["EMAIL_WEBHOOK_SECRET"])
    # a bare reference, or one that fails when unset (`:?message`); never `:-default`, `-default`,
    # `:=`, `=` or a literal value
    assert re.fullmatch(r"\$\{EMAIL_WEBHOOK_SECRET(:?\?[^}]*)?\}", value), value
