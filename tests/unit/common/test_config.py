from decimal import Decimal

import pytest
from pydantic import ValidationError

from common.config import Settings, get_settings
from common.money import Money

REQUIRED = {
    "DATABASE_URL": "postgresql+asyncpg://u:p@localhost/db",
    "VALKEY_URL": "redis://localhost:6379/0",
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


def test_get_settings_cached() -> None:
    assert get_settings() is get_settings()


def test_get_settings_cache_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    first = get_settings()
    monkeypatch.setenv("S3_BUCKET", "changed")
    assert get_settings() is first
    get_settings.cache_clear()
    assert get_settings().s3_bucket == "changed"
