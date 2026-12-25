"""Application settings (plan §13). The only place that reads configuration (AGENTS.md)."""

from __future__ import annotations

import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import parse_qs, urlsplit

from pydantic import AliasChoices, AwareDatetime, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from common.clock import (
    DEMO_DATABASE,
    database_name,
    fixed_clock_allowed,
    refusal_message,
    running_clock_allowed,
    running_refusal_message,
)
from common.money import Money

# scheme://host[:port] as a browser writes it in the Origin header
_ORIGIN = re.compile(
    r"(?P<scheme>https?)://[a-z0-9-]+(?:\.[a-z0-9-]+)*(?::(?P<port>[1-9][0-9]{0,4}))?"
)
_DEFAULT_PORT = {"http": 80, "https": 443}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # Settings carry DSNs with passwords: validation errors must never echo input values.
        hide_input_in_errors=True,
    )

    environment: Literal["dev", "test", "prod"] = "dev"
    database_url: SecretStr
    valkey_url: SecretStr
    s3_endpoint_url: str | None = None
    s3_bucket: str = "harborline-messages"
    s3_access_key: SecretStr | None = None
    s3_secret_key: SecretStr | None = None
    s3_region: str = "us-east-1"
    # Inbound email webhook (contracts/rest-api.md "Channels"). NO default: the API refuses to
    # start unless the secret has at least 32 bytes (owner decision E, changelog v1.1.5).
    email_webhook_secret: SecretStr | None = None
    # authserv-id whose Authentication-Results headers are trusted (identify_sender, M3.3).
    email_authserv_id: str = "mx.harborline.example"
    email_max_body_bytes: int = 60 * 1024 * 1024
    business_tz: str = "Asia/Shanghai"
    budget_usd_per_ticket: Decimal = Decimal("0.50")
    model_reasoning: str = "claude-sonnet-5-5"
    model_fast: str = "claude-haiku-5-5"
    # How a running service gets its models: `unavailable` (every model step takes its failure
    # path), `replay` (committed cassettes under CASSETTE_DIR only) or `live` (real calls through
    # the cost ledger, suite `runtime`). `live` refuses to start unless RUNTIME_LIVE_MODELS=true
    # and RUNTIME_LEDGER_PATH is set (M5.0b, owner ruling A, changelog v1.1.15).
    model_mode: Literal["unavailable", "replay", "live"] = "unavailable"
    cassette_dir: Path = Path("evals/cassettes")
    # Price table of the cost ledger (USD per million tokens per model). The worker container
    # gets the committed file as a read-only single-file mount (owner ruling 2026-12-19).
    price_table_path: Path = Path("evals/ledger/prices.yaml")
    # Explicit opt-in to real model calls from a running service. Default off: with a key
    # present and this off, no model request leaves the process.
    runtime_live_models: bool = False
    # The runtime ledger file of MODEL_MODE=live (no default; never the committed eval ledger
    # evals/ledger/ledger.jsonl). Its caps: USD 0.50 per UTC day, `budget_usd_per_ticket`, project.
    # The api reads it to show what live use has cost today.
    runtime_ledger_path: Path | None = None
    # The committed eval ledger, read only (it counts toward the project cap); unset: the
    # repository's own file, which an image does not have.
    eval_ledger_path: Path | None = None
    # Placed by the owner; used by `make test-live` and by MODEL_MODE=live (agent.llm.live).
    anthropic_api_key: SecretStr | None = None
    erp_adapter: Literal["odoo", "fake"] = "fake"
    odoo_url: str | None = None
    odoo_db: str = "odoo"
    # Written by `make odoo-bootstrap` (never in .env); read only by the ERP adapter host side.
    odoo_api_key_file: Path = Path(".secrets/odoo_api_key")
    # FakeErpAdapter seed (JSONL written by `make seed`); used only when ERP_ADAPTER=fake.
    erp_fake_seed_dir: Path = Path("data/build")
    # logistics-mock base URL, e.g. http://127.0.0.1:${LOGISTICS_PORT} on the host.
    logistics_url: str | None = None
    # commerce-mcp: bearer token callers must present on /mcp (required to serve /mcp), and
    # the Host header values the MCP endpoint accepts (DNS-rebinding guard; `host:*` = any port).
    mcp_service_token: SecretStr | None = None
    # commerce-mcp endpoint the worker calls (the full URL of its /mcp path). Unset → the worker
    # starts, but every tool call is `Unavailable` (mail goes to human_review/erp_unavailable).
    mcp_url: str | None = None
    mcp_allowed_hosts: list[str] = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*"]
    # commerce-mcp's own Postgres schema `mcp` (idempotency, token uses, write audit). Runtime
    # connections use the least-privilege role `mcp_app` (MCP_DATABASE_URL); only Alembic uses
    # the schema owner `mcp` (MCP_MIGRATE_DATABASE_URL). Unset MCP_DATABASE_URL → the in-memory
    # store (ERP_ADAPTER=fake dev runs only).
    mcp_database_url: SecretStr | None = None
    mcp_migrate_database_url: SecretStr | None = None
    # LangGraph checkpointer (M5.1a): DSN of the worker role `app_worker`, plain `postgresql://`
    # scheme (psycopg, not asyncpg). Set for the worker only, never for the api. Checkpoints hold
    # email text and tool results, so schema `lg_checkpoints` is readable and writable by the
    # worker role only (owner ruling C, changelog v1.1.15); unset → no checkpointer.
    checkpoint_database_url: SecretStr | None = None
    # Host-side DSN of the api's runtime role `app_api` (M5.4a, m5b-plan §2.8; derived by
    # scripts/dev_env.sh from APP_API_DB_PASSWORD). Used by host-side tools and tests that must
    # act as the api; the api container gets the role through its own DATABASE_URL. Never set for
    # the worker or commerce-mcp.
    api_database_url: SecretStr | None = None
    # Write tools that may run WITHOUT an approval token when the server-side policy verdict is
    # auto_approve (comma-separated tool names; default empty: every R2/R3 write needs a token).
    # Never taken from a request. Unknown names make commerce-mcp refuse to start.
    mcp_auto_execute_actions: Annotated[frozenset[str], NoDecode] = frozenset()
    # M6.1c (owner decision 3, 2026-12-20): the WORKER's own allowlist of money actions it may
    # send without an approval request when the risk gate's outcome is `auto` (same format as
    # MCP_AUTO_EXECUTE_ACTIONS; default empty). Both lists must name an action before it runs
    # token-free: with either empty, every R2/R3 write waits for an approval.
    agent_auto_execute_actions: Annotated[frozenset[str], NoDecode] = frozenset()
    # M6.2a: our own mail domains (comma-separated), never flagged as look-alikes and protected
    # like a buyer's contact domain by the worker's look-alike check. Demo default only.
    own_mail_domains: Annotated[frozenset[str], NoDecode] = frozenset({"harborline.example"})
    # Approval tokens (Ed25519, plan §4.5): commerce-mcp verifies with the public JWKS; only
    # the API signs (private key, PKCS8 PEM). Both written by scripts/approval_keys.py in dev.
    approval_verify_keys_file: Path | None = None
    approval_signing_key_file: Path | None = None
    # M7.B4: the one origin the console is served from, compared exactly with the Origin header of
    # a sign-in and of every console request that changes something. Anything but
    # scheme://host[:port] stops the start.
    console_origin: str = "http://localhost:3000"
    # M5.6 approval SLA cron (worker): off unless enabled. A running dev worker would otherwise
    # run it on the wall clock against the dev database and act on test rows during `make check`.
    approval_sla_cron_enabled: bool = False
    # M5.7 sweeper (worker): off unless enabled, for the same reason (it would re-enqueue the
    # unprocessed test messages of the dev database).
    sweeper_enabled: bool = False
    # TEI (text-embeddings-inference) base URLs, e.g. http://127.0.0.1:${TEI_EMBED_PORT}. Unset:
    # KB ingestion refuses to run; nothing in `make check` needs TEI.
    tei_embed_url: str | None = None
    tei_rerank_url: str | None = None
    # Stored with every chunk (kb_chunks.embedding_model): a different name re-embeds the KB.
    embedding_model: str = "BAAI/bge-m3"
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    # M6.3: the worker's SMTP relay (dev: Mailpit, `mailpit:1025` in compose). Unset → the worker's
    # outbound port refuses every send (fail closed). No credentials: Mailpit needs none.
    smtp_host: str | None = None
    smtp_port: int = 1025
    smtp_from: str = "support@harborline.example"
    otel_exporter: Literal["none", "console", "otlp"] = "none"
    otel_exporter_otlp_endpoint: str | None = None
    # Traces in Langfuse (M8.2, infra/compose.obs.yml): the worker's project keys, and for the api
    # the page of a trace without its id. Unset: no "Open trace".
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_trace_url: str | None = None
    log_level: str = "INFO"
    # M6.4 demo clock (common.clock): a constant "now" for api and worker, env
    # HARBORLINE_FIXED_NOW (ISO-8601 with offset; empty = unset). Allowed only with
    # MODEL_MODE=replay and ERP_ADAPTER=fake; set by `make demo` only.
    fixed_now: AwareDatetime | None = Field(
        default=None, validation_alias=AliasChoices("HARBORLINE_FIXED_NOW")
    )

    # M8.1: the running clock of the live demo (common.clock), set by `make demo-live` only.
    clock_offset_seconds: int | None = Field(
        default=None, validation_alias=AliasChoices("HARBORLINE_CLOCK_OFFSET_SECONDS")
    )

    # M9.1: the state file of the public demo (common.public_demo); set by infra/compose.prod.yml
    # only. Set, the API offers the one-click sign-in and refuses what has no recorded answer.
    public_demo_state: Path | None = Field(
        default=None, validation_alias=AliasChoices("HARBORLINE_PUBLIC_DEMO_STATE")
    )
    # "yes" when the machine that starts the public demo has an Anthropic key set. The compose file
    # passes this word on, never the key.
    anthropic_key_present: str = Field(
        default="", validation_alias=AliasChoices("HARBORLINE_ANTHROPIC_KEY_PRESENT")
    )
    # KB searches answered from this directory of stored embeddings and scores (rag.search_cache)
    # instead of the two search models; a search that is not stored is `unavailable`.
    kb_search_cache_dir: Path | None = None

    @field_validator("public_demo_state", "kb_search_cache_dir", mode="before")
    @classmethod
    def _blank_path_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("fixed_now", "clock_offset_seconds", mode="before")
    @classmethod
    def _blank_clock_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _fixed_now_only_in_the_demo(self) -> Self:
        if self.fixed_now is not None and not fixed_clock_allowed(
            self.model_mode, self.erp_adapter
        ):
            raise ValueError(refusal_message(self.model_mode, self.erp_adapter))
        if self.clock_offset_seconds is not None and (
            self.fixed_now is not None
            or not running_clock_allowed(self.model_mode, self.erp_adapter, self.database)
        ):
            raise ValueError(running_refusal_message())
        return self

    @model_validator(mode="after")
    def _public_demo_costs_nothing(self) -> Self:
        if self.public_demo_state is None:
            return self
        if self.anthropic_key_present.strip() or (
            self.anthropic_api_key is not None and self.anthropic_api_key.get_secret_value()
        ):
            raise ValueError("the public demo refuses to start while ANTHROPIC_API_KEY is set")
        if (
            self.model_mode != "replay"
            or self.runtime_live_models
            or self.erp_adapter != "fake"
            or self.fixed_now is None
            or self.database != DEMO_DATABASE
        ):
            raise ValueError(
                "the public demo needs MODEL_MODE=replay, RUNTIME_LIVE_MODELS off,"
                f" ERP_ADAPTER=fake, HARBORLINE_FIXED_NOW and the database {DEMO_DATABASE}"
            )
        return self

    @model_validator(mode="after")
    def _otlp_needs_endpoint(self) -> Self:
        if self.otel_exporter == "otlp" and not self.otel_exporter_otlp_endpoint:
            raise ValueError("OTEL_EXPORTER=otlp requires OTEL_EXPORTER_OTLP_ENDPOINT")
        return self

    @field_validator("mcp_auto_execute_actions", "agent_auto_execute_actions", mode="before")
    @classmethod
    def _split_actions(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("own_mail_domains", mode="before")
    @classmethod
    def _split_domains(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(p.strip().lower() for p in value.split(",") if p.strip())
        return value

    @field_validator("smtp_host", mode="before")
    @classmethod
    def _blank_host_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("console_origin", mode="after")
    @classmethod
    def _one_exact_origin(cls, value: str) -> str:
        match = _ORIGIN.fullmatch(value)
        port = int(match["port"]) if match and match["port"] else None
        if (
            match is None
            or (port is not None and port > 65535)
            or port == _DEFAULT_PORT[match["scheme"]]
        ):
            raise ValueError(
                "CONSOLE_ORIGIN must be http(s)://host[:port]: lower case, no path or trailing"
                " slash, no default port"
            )
        return value

    @field_validator("valkey_url", mode="after")
    @classmethod
    def _valkey_db_not_zero(cls, value: SecretStr) -> SecretStr:
        # DB 0 is reserved for Langfuse (plan §2.1). A missing index means DB 0 in redis-py.
        parts = urlsplit(value.get_secret_value())
        raw = parts.path.lstrip("/")
        query_db = parse_qs(parts.query).get("db")
        if query_db:
            raw = query_db[-1]
        if raw == "":
            raw = "0"
        if not raw.isdigit():
            raise ValueError("VALKEY_URL database index must be an integer")
        if int(raw) == 0:
            raise ValueError(
                "VALKEY_URL must not use Valkey DB 0 (reserved for Langfuse); use /1 or higher"
            )
        return value

    @property
    def database(self) -> str:
        return database_name(self.database_url.get_secret_value())

    @property
    def demo_clock(self) -> bool:
        """The service clock is not the real one (the database's own times are)."""
        return self.fixed_now is not None or self.clock_offset_seconds is not None

    @property
    def live_demo(self) -> bool:
        """`make demo-live`: live models, only on the demo database with the fake ERP."""
        return (
            self.model_mode == "live"
            and self.erp_adapter == "fake"
            and self.database == DEMO_DATABASE
        )

    @property
    def public_demo(self) -> bool:
        return self.public_demo_state is not None

    def odoo_api_key(self) -> SecretStr | None:
        if not self.odoo_api_key_file.is_file():
            return None
        return SecretStr(self.odoo_api_key_file.read_text(encoding="utf-8").strip())

    @property
    def odoo_api_key_expires_file(self) -> Path:
        return self.odoo_api_key_file.with_name(self.odoo_api_key_file.name + ".expires")

    @property
    def budget_per_ticket(self) -> Money:
        return Money.from_decimal(self.budget_usd_per_ticket, "USD")

    @property
    def budget_micro_usd_per_ticket(self) -> int:
        return self.budget_per_ticket.amount_minor * 10_000


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]  # required fields come from env


__all__ = ["Settings", "get_settings"]
