"""M6.3: SMTP_HOST, SMTP_PORT, SMTP_FROM; the worker's outbound port is the SMTP adapter when a
host is configured and the refusing port otherwise; compose and `.env.example` follow.

Pin (lead): settings SMTP_HOST, SMTP_PORT, SMTP_FROM (compose worker -> mailpit:1025; commented
`.env.example` lines; no credentials needed for Mailpit)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr

from common.config import Settings, get_settings
from fakes.m63_env import Late

REPO = Path(__file__).resolve().parents[3]
BASE: dict[str, Any] = {
    "database_url": "postgresql+asyncpg://u:p@h/db",
    "valkey_url": "redis://h:6379/1",
}


def make(**kw: Any) -> Settings:
    return Settings(_env_file=None, **BASE, **kw)  # type: ignore[call-arg, arg-type]


@pytest.fixture(autouse=True)
def clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_FROM", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    get_settings.cache_clear()


def test_the_defaults_fail_closed() -> None:
    s = make()
    assert s.smtp_host is None  # no host: nothing can send
    assert s.smtp_port == 1025
    assert s.smtp_from == "support@harborline.example"


def test_the_three_variables_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMTP_HOST", "mailpit")
    monkeypatch.setenv("SMTP_PORT", "2525")
    monkeypatch.setenv("SMTP_FROM", "desk@harborline.example")
    s = make()
    assert (s.smtp_host, s.smtp_port, s.smtp_from) == ("mailpit", 2525, "desk@harborline.example")


def test_a_blank_host_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMTP_HOST", "")
    assert not make().smtp_host


def test_no_credentials_setting_exists() -> None:
    """Mailpit needs none; a field for them would invite a secret in the settings."""
    names = set(Settings.model_fields)
    assert not {
        n
        for n in names
        if n.startswith("smtp_") and n not in {"smtp_host", "smtp_port", "smtp_from"}
    }
    assert not any(
        isinstance(f.annotation, type) and f.annotation is SecretStr and "smtp" in n
        for n, f in Settings.model_fields.items()
    )


def test_build_outbound_picks_the_adapter_by_the_host() -> None:
    worker = Late("worker.main")
    smtp_cls = Late("agent.outbound_smtp").SmtpOutboundMail
    from agent.outbound import RefusingOutboundMail

    assert isinstance(worker.build_outbound(make()), RefusingOutboundMail)
    got = worker.build_outbound(
        make(smtp_host="mailpit", smtp_port=1025, smtp_from="a@harborline.example")
    )
    assert isinstance(got, smtp_cls)


async def test_on_startup_wires_the_one_outbound_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from worker.main import on_shutdown, on_startup

    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.delenv("APPROVAL_SIGNING_KEY_FILE", raising=False)
    monkeypatch.setenv("CHECKPOINT_DATABASE_URL", "postgresql://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("VALKEY_URL", "redis://:secret@example.test:6390/2")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    monkeypatch.setenv("SMTP_HOST", "mailpit")
    get_settings.cache_clear()
    ctx: dict[str, Any] = {}
    try:
        await on_startup(ctx)
        assert isinstance(ctx["outbound"], Late("agent.outbound_smtp").SmtpOutboundMail)
    finally:
        await on_shutdown(ctx)
        get_settings.cache_clear()


def test_the_worker_no_longer_hardwires_the_refusing_port() -> None:
    source = (REPO / "apps" / "worker" / "src" / "worker" / "main.py").read_text("utf-8")
    assert "outbound = RefusingOutboundMail()" not in source
    assert "build_outbound(" in source


def test_compose_points_the_worker_at_mailpit() -> None:
    services = yaml.safe_load((REPO / "infra" / "compose.dev.yml").read_text("utf-8"))["services"]
    env = services["worker"]["environment"]
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env)
    assert str(env["SMTP_HOST"]) == "mailpit"
    assert str(env["SMTP_PORT"]) == "1025"
    assert "SMTP_FROM" in env
    assert "mailpit" in (services["worker"].get("depends_on") or {})
    for other in ("api", "commerce-mcp"):  # only the worker sends
        other_env = services[other].get("environment") or {}
        assert not any(str(k).startswith("SMTP_") for k in other_env), other


def test_env_example_has_the_host_side_values_and_a_commented_from_line() -> None:
    text = (REPO / ".env.example").read_text("utf-8")
    assert re.search(r"^SMTP_HOST=", text, re.MULTILINE)
    assert re.search(r"^SMTP_PORT=", text, re.MULTILINE)
    assert re.search(r"^#\s*SMTP_FROM=\S+", text, re.MULTILINE)
    assert not re.search(r"^SMTP_(USER|PASSWORD)", text, re.MULTILINE)
