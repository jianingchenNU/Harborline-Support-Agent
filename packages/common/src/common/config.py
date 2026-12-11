"""Application settings (plan §13). The only place that reads configuration (AGENTS.md)."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from typing import Literal, Self

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from common.money import Money


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", case_sensitive=False, extra="ignore"
    )

    environment: Literal["dev", "test", "prod"] = "dev"
    database_url: SecretStr
    valkey_url: SecretStr
    s3_endpoint_url: str | None = None
    s3_bucket: str = "harborline-messages"
    business_tz: str = "Asia/Shanghai"
    budget_usd_per_ticket: Decimal = Decimal("0.50")
    model_reasoning: str = "claude-sonnet-5-5"
    model_fast: str = "claude-haiku-5-5"
    erp_adapter: Literal["odoo", "fake"] = "fake"
    otel_exporter: Literal["none", "console", "otlp"] = "none"
    otel_exporter_otlp_endpoint: str | None = None
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _otlp_needs_endpoint(self) -> Self:
        if self.otel_exporter == "otlp" and not self.otel_exporter_otlp_endpoint:
            raise ValueError("OTEL_EXPORTER=otlp requires OTEL_EXPORTER_OTLP_ENDPOINT")
        return self

    @property
    def budget_per_ticket(self) -> Money:
        return Money.from_decimal(self.budget_usd_per_ticket, "USD")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]  # required fields come from env


__all__ = ["Settings", "get_settings"]
