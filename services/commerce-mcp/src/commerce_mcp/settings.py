"""commerce-mcp's own settings (M5.2a fix; plan §2.1, §13). The only place commerce-mcp reads
configuration; it never imports `common.config`.

Owner instructions (M5.2a fix, after the container failed at start-up with "2 validation errors
for Settings"): "Do NOT pass DATABASE_URL or VALKEY_URL into the commerce-mcp container.
DATABASE_URL carries the app role's credentials; commerce-mcp must hold only its own mcp_app
credentials. Make the service independent of settings it does not use: either its own settings
class with only the fields it needs, or make those two fields required only where they are used
(API and worker still refuse to start without them). No start-up guard is weakened."

Only the fields commerce-mcp reads (asgi.build_app, create_app, logging). Same names, parsing,
validators and defaults as the matching fields of `common.config.Settings`, except that
MCP_DATABASE_URL is required here (no in-memory store in a running server). The app's
DATABASE_URL, VALKEY_URL, checkpoint, model, S3, webhook and signing-key settings are not fields,
so values of them in the environment or in `.env` are ignored (`extra="ignore"`).

`.env` is read when present in the working directory (host-side dev runs such as `uv run uvicorn
commerce_mcp.asgi:app` from the repository root); the container image has no `.env`, so there
the compose service's environment is the whole input.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AliasChoices, AwareDatetime, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from common.clock import (
    database_name,
    fixed_clock_allowed,
    refusal_message,
    running_clock_allowed,
    running_refusal_message,
)


class McpSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # MCP_DATABASE_URL carries a password: validation errors must never echo input values.
        hide_input_in_errors=True,
    )

    # Schema `mcp` (idempotency, token uses, write audit) as the least-privilege runtime role
    # `mcp_app`; never the schema owner (refused at start-up, R10). Required.
    mcp_database_url: SecretStr
    # Bearer token callers must present on /mcp; build_app refuses to start without it.
    mcp_service_token: SecretStr | None = None
    # Host header values /mcp accepts (DNS-rebinding guard; `host:*` = any port). JSON list.
    mcp_allowed_hosts: list[str] = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*"]
    # Write tools that may run WITHOUT an approval token when the server-side policy verdict is
    # auto_approve (comma-separated tool names; default empty: every R2/R3 write needs a token).
    # Never taken from a request. Unknown names make commerce-mcp refuse to start.
    mcp_auto_execute_actions: Annotated[frozenset[str], NoDecode] = frozenset()
    # logistics-mock base URL; build_app refuses to start without it.
    logistics_url: str | None = None
    erp_adapter: Literal["odoo", "fake"] = "fake"
    # FakeErpAdapter seed (JSONL written by `make seed`); used only when ERP_ADAPTER=fake.
    erp_fake_seed_dir: Path = Path("data/build")
    # Public JWKS (Ed25519) that verifies approval tokens; ERP_ADAPTER=odoo refuses without it.
    approval_verify_keys_file: Path | None = None
    # ERP_ADAPTER=odoo: JSON-2 base URL, database and API key file (written by
    # `make odoo-bootstrap`, never in .env); refuses to start without a URL or a non-empty,
    # readable key file. MCP_ODOO_URL is the in-network address the container uses (compose
    # default http://odoo:8069, owner ruling 2026-12-19); ODOO_URL is the host-side address in
    # .env, used only when MCP_ODOO_URL is unset (host-side dev runs; compose never passes it).
    mcp_odoo_url: str | None = None
    odoo_url: str | None = None
    odoo_db: str = "odoo"
    odoo_api_key_file: Path = Path(".secrets/odoo_api_key")
    log_level: str = "INFO"
    # M6.4 demo clock (common.clock): HARBORLINE_FIXED_NOW, honoured only with ERP_ADAPTER=fake.
    # commerce-mcp has no model, so it has no MODEL_MODE; the replay condition is enforced by
    # api and worker on the same `make demo` command. Set by `make demo` only.
    fixed_now: AwareDatetime | None = Field(
        default=None, validation_alias=AliasChoices("HARBORLINE_FIXED_NOW")
    )

    # M8.1: the running clock of the live demo (common.clock), set by `make demo-live` only.
    clock_offset_seconds: int | None = Field(
        default=None, validation_alias=AliasChoices("HARBORLINE_CLOCK_OFFSET_SECONDS")
    )

    @field_validator("fixed_now", "clock_offset_seconds", mode="before")
    @classmethod
    def _blank_clock_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _fixed_now_only_in_the_demo(self) -> Self:
        if self.fixed_now is not None and not fixed_clock_allowed(None, self.erp_adapter):
            raise ValueError(refusal_message(None, self.erp_adapter))
        if self.clock_offset_seconds is not None and (
            self.fixed_now is not None
            or not running_clock_allowed(None, self.erp_adapter, self.database)
        ):
            raise ValueError(running_refusal_message())
        return self

    @property
    def database(self) -> str:
        return database_name(self.mcp_database_url.get_secret_value())

    @field_validator("mcp_auto_execute_actions", mode="before")
    @classmethod
    def _split_actions(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(part.strip() for part in value.split(",") if part.strip())
        return value

    def odoo_json2_url(self) -> str | None:
        return self.mcp_odoo_url or self.odoo_url or None

    def odoo_api_key(self) -> SecretStr:
        """The Odoo API key from ODOO_API_KEY_FILE. Raises RuntimeError naming the variable (never
        the content) when the file is missing, unreadable or empty."""
        path = self.odoo_api_key_file
        try:
            value = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            raise RuntimeError(
                f"ERP_ADAPTER=odoo: ODOO_API_KEY_FILE {path} does not exist "
                "(run make odoo-bootstrap)"
            ) from None
        except (OSError, UnicodeDecodeError) as exc:
            raise RuntimeError(
                f"ERP_ADAPTER=odoo: ODOO_API_KEY_FILE {path} is not readable "
                f"({type(exc).__name__}; the container runs as HOST_UID:HOST_GID, see make env)"
            ) from None
        if not value:
            raise RuntimeError(
                f"ERP_ADAPTER=odoo: ODOO_API_KEY_FILE {path} is empty (run make odoo-bootstrap)"
            )
        return SecretStr(value)


@lru_cache(maxsize=1)
def get_mcp_settings() -> McpSettings:
    return McpSettings()  # pyright: ignore[reportCallIssue]  # required fields come from env


__all__ = ["McpSettings", "get_mcp_settings"]
