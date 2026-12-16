from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from common.config import Settings, get_settings
from common.money import Money

REQUIRED = {
    "DATABASE_URL": "postgresql+asyncpg://u:p@localhost/db",
    "VALKEY_URL": "redis://localhost:6379/1",
}

OPTIONAL = [
    "ENVIRONMENT",
    "S3_ENDPOINT_URL",
    "S3_BUCKET",
    "BUSINESS_TZ",
    "BUDGET_USD_PER_TICKET",
    "MODEL_REASONING",
    "MODEL_FAST",
    "ERP_ADAPTER",
    "OTEL_EXPORTER",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "LOG_LEVEL",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in OPTIONAL:
        monkeypatch.delenv(k, raising=False)
    for k, v in REQUIRED.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()


def _field(settings: Settings, name: str) -> Any:
    return getattr(settings, name)  # fields added by the M2 gate fixes


def make() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_defaults() -> None:
    s = make()
    assert s.environment == "dev"
    assert s.s3_endpoint_url is None
    assert s.s3_bucket == "harborline-messages"
    assert s.business_tz == "Asia/Shanghai"
    assert s.budget_usd_per_ticket == Decimal("0.50")
    assert s.model_reasoning == "claude-sonnet-5-5"
    assert s.model_fast == "claude-haiku-5-5"
    assert s.erp_adapter == "fake"
    assert s.otel_exporter == "none"
    assert s.otel_exporter_otlp_endpoint is None
    assert s.log_level == "INFO"


def test_secrets_are_masked() -> None:
    s = make()
    assert s.database_url.get_secret_value() == REQUIRED["DATABASE_URL"]
    assert s.valkey_url.get_secret_value() == REQUIRED["VALKEY_URL"]
    assert REQUIRED["DATABASE_URL"] not in repr(s)
    assert REQUIRED["VALKEY_URL"] not in str(s)


def test_budget_per_ticket_money() -> None:
    assert make().budget_per_ticket == Money(amount_minor=50, currency="USD")


def test_budget_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BUDGET_USD_PER_TICKET", "1.25")
    assert make().budget_per_ticket == Money(amount_minor=125, currency="USD")


def test_case_insensitive_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("s3_bucket", "other")
    monkeypatch.setenv("Log_Level", "DEBUG")
    s = make()
    assert s.s3_bucket == "other"
    assert s.log_level == "DEBUG"


def test_extra_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TOTALLY_UNKNOWN", "x")
    assert make().environment == "dev"


def test_missing_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL")
    with pytest.raises(ValidationError):
        make()
    monkeypatch.setenv("DATABASE_URL", REQUIRED["DATABASE_URL"])
    monkeypatch.delenv("VALKEY_URL")
    with pytest.raises(ValidationError):
        make()


@pytest.mark.parametrize(
    ("key", "value"),
    [("ENVIRONMENT", "staging"), ("ERP_ADAPTER", "sap"), ("OTEL_EXPORTER", "zipkin")],
)
def test_literal_rejected(monkeypatch: pytest.MonkeyPatch, key: str, value: str) -> None:
    monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError):
        make()


def test_otlp_requires_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER", "otlp")
    with pytest.raises(ValidationError):
        make()


def test_otlp_with_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER", "otlp")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")
    s = make()
    assert s.otel_exporter == "otlp"
    assert s.otel_exporter_otlp_endpoint == "http://localhost:4318"


# --- M1.0a: Valkey DB 0 is reserved for Langfuse -------------------------------------------
@pytest.mark.parametrize(
    "url",
    [
        "redis://h:6379/0",
        "redis://:pw@h:6379/0",
        "rediss://h/0",
        "redis://h:6379/1?db=0",
        "redis://h:6379",
        "redis://h:6379/",
    ],
)
def test_valkey_db0_rejected(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("VALKEY_URL", url)
    with pytest.raises(ValidationError, match=r"DB 0.*Langfuse|Langfuse.*DB 0"):
        make()


@pytest.mark.parametrize(
    "url",
    [
        "redis://h:6379/1",
        "redis://h:6379/2",
        "redis://h:6379/15",
        "redis://h:6379?db=3",
        "redis://h:6379/0?db=3",
    ],
)
def test_valkey_db_nonzero_accepted(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("VALKEY_URL", url)
    assert make().valkey_url.get_secret_value() == url


@pytest.mark.parametrize(
    "url", ["redis://h:6379/abc", "redis://h:6379/1?db=x", "redis://:s3cr3tpw@h:6379/abc"]
)
def test_valkey_db_non_integer_rejected(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("VALKEY_URL", url)
    with pytest.raises(ValidationError):
        make()


@pytest.mark.parametrize(
    "url",
    [
        "redis://:s3cr3tpw@h:6379/0",
        "redis://user:s3cr3tpw@h:6379",
        "redis://:s3cr3tpw@h:6379/abc",
    ],
)
def test_valkey_error_does_not_leak_password(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("VALKEY_URL", url)
    with pytest.raises(ValidationError) as exc:
        make()
    assert "s3cr3tpw" not in str(exc.value)
    assert "s3cr3tpw" not in repr(exc.value)


def test_get_settings_cached() -> None:
    assert get_settings() is get_settings()


def test_get_settings_cache_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    first = get_settings()
    monkeypatch.setenv("S3_BUCKET", "changed")
    assert get_settings() is first
    get_settings.cache_clear()
    assert get_settings().s3_bucket == "changed"


# --- M1.3: Odoo settings and API key file ---------------------------------------------------
def test_odoo_defaults() -> None:

    s = make()
    assert s.odoo_url is None
    assert s.odoo_db == "odoo"
    assert s.odoo_api_key_file == Path(".secrets/odoo_api_key")
    assert s.odoo_api_key_expires_file == Path(".secrets/odoo_api_key.expires")


def test_odoo_api_key_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ODOO_API_KEY_FILE", str(tmp_path / "missing"))
    assert make().odoo_api_key() is None


def test_odoo_api_key_present_stripped_and_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "odoo_api_key"
    f.write_text("  abc123secret\n")
    monkeypatch.setenv("ODOO_API_KEY_FILE", str(f))
    key = make().odoo_api_key()
    assert key is not None
    assert key.get_secret_value() == "abc123secret"
    assert "abc123secret" not in repr(key)


def test_odoo_api_key_expires_file_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ODOO_API_KEY_FILE", str(tmp_path / "k"))
    assert make().odoo_api_key_expires_file == tmp_path / "k.expires"


def test_odoo_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ODOO_URL", "http://odoo:8069")
    monkeypatch.setenv("ODOO_DB", "harborline")
    s = make()
    assert s.odoo_url == "http://odoo:8069"
    assert s.odoo_db == "harborline"


# --- M2 gate G9 / G12 --------------------------------------------------------------------------
def test_auto_execute_actions_default_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_AUTO_EXECUTE_ACTIONS", raising=False)
    assert set(_field(make(), "mcp_auto_execute_actions")) == set()


def test_auto_execute_actions_are_a_comma_separated_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_AUTO_EXECUTE_ACTIONS", "issue_credit_note, cancel_order")
    assert set(_field(make(), "mcp_auto_execute_actions")) == {"issue_credit_note", "cancel_order"}
    monkeypatch.setenv("MCP_AUTO_EXECUTE_ACTIONS", "")
    assert set(_field(make(), "mcp_auto_execute_actions")) == set()


def test_the_mcp_runtime_and_migration_urls_are_separate_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MCP_DATABASE_URL", "postgresql+asyncpg://mcp_app:a@localhost/db")
    monkeypatch.setenv("MCP_MIGRATE_DATABASE_URL", "postgresql+asyncpg://mcp:b@localhost/db")
    s = make()
    migrate = _field(s, "mcp_migrate_database_url")
    assert s.mcp_database_url is not None
    assert migrate is not None
    assert "mcp_app" in s.mcp_database_url.get_secret_value()
    assert "mcp:b" in migrate.get_secret_value()
    assert "mcp:b@" not in repr(s)  # masked
    monkeypatch.delenv("MCP_MIGRATE_DATABASE_URL")
    monkeypatch.delenv("MCP_DATABASE_URL")
    assert _field(make(), "mcp_migrate_database_url") is None
