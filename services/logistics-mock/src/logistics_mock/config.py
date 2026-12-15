"""logistics-mock settings (pydantic-settings). The only place this service reads configuration."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AwareDatetime, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class LogisticsSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # The DSN carries a password: validation errors must never echo input values.
        hide_input_in_errors=True,
        # Fields may be passed by name (tests) as well as by their env alias.
        validate_by_name=True,
        validate_by_alias=True,
    )

    # Own role `logistics` (schema `logistics`); never the app's DATABASE_URL.
    database_url: SecretStr = Field(validation_alias="LOGISTICS_DATABASE_URL")
    environment: Literal["dev", "test", "prod"] = "dev"
    # Initial simulation clock for the loader when the seed has no ACT event (optional).
    sim_start: AwareDatetime | None = Field(default=None, validation_alias="LOGISTICS_SIM_START")
    # `POST /v1/sim/advance` moves the simulated clock: off unless explicitly enabled (dev compose
    # sets it so `make seed` can advance the clock). The environment name does not decide this.
    enable_sim_advance: bool = Field(default=False, validation_alias="LOGISTICS_ENABLE_SIM_ADVANCE")
    log_level: str = "INFO"


@lru_cache(maxsize=1)
def get_settings() -> LogisticsSettings:
    return LogisticsSettings()  # pyright: ignore[reportCallIssue]  # required fields come from env


__all__ = ["LogisticsSettings", "get_settings"]
