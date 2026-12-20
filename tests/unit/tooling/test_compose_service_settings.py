"""M5.2a fix: every service loads its settings from exactly the environment its compose service
defines (no .env file, derived from infra/compose.dev.yml so the two cannot drift apart).

Owner diagnosis (commerce-mcp container failing at start-up): "pydantic ValidationError: 2
validation errors for Settings". common.config.Settings has exactly two required fields without a
default, database_url and valkey_url, and the commerce-mcp compose service passes neither (only
MCP_DATABASE_URL). Local tests pass because they read the project's .env; the container has no
.env."

Owner instructions:
1. Do NOT pass DATABASE_URL or VALKEY_URL into the commerce-mcp container. DATABASE_URL carries
   the app role's credentials; commerce-mcp must hold only its own mcp_app credentials. Make the
   service independent of settings it does not use: either its own settings class with only the
   fields it needs, or make those two fields required only where they are used (API and worker
   still refuse to start without them). No start-up guard is weakened.
2. Test: with only the environment variables the compose service defines (no .env file readable,
   no DATABASE_URL, no VALKEY_URL), commerce-mcp's settings load and the app starts. Derive the
   variable list from the compose file so the test fails when the two drift apart. Add the mirror
   test for API and worker: each loads with exactly the variables its compose service defines.
4. Check whether any other new M5 setting has the same problem in the api and worker services
   (for example the checkpoint database address and RUNTIME_LIVE_MODELS).

Interface fixed here (chosen design): `commerce_mcp.settings.McpSettings` (pydantic-settings,
`env_file` not required) and `get_mcp_settings()`; MCP_DATABASE_URL is required there. It has no
database_url, valkey_url, checkpoint, model, S3 or webhook field. commerce-mcp code does not
import `common.config`. `common.config.Settings` keeps database_url and valkey_url required.
"""

from __future__ import annotations

import ast
import base64
import importlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

REPO = Path(__file__).resolve().parents[3]
COMPOSE_DIR = REPO / "infra"
SERVICES: dict[str, Any] = yaml.safe_load((COMPOSE_DIR / "compose.dev.yml").read_text("utf-8"))[
    "services"
]

# Settings the commerce-mcp service must NOT be able to see or need.
FORBIDDEN_MCP_FIELDS = (
    "database_url",
    "valkey_url",
    "checkpoint_database_url",
    "mcp_migrate_database_url",
    "s3_endpoint_url",
    "s3_access_key",
    "s3_secret_key",
    "email_webhook_secret",
    "anthropic_api_key",
    "model_mode",
    "model_reasoning",
    "model_fast",
    "runtime_live_models",
    "approval_signing_key_file",
)

_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?+])([^}]*))?\}")


# ---------------------------------------------------------------- compose helpers


def _dummy(name: str) -> str:
    """A value of the right shape for a host-side variable (compose reads .env; tests never do)."""
    if name.endswith("PORT"):
        return "18000"
    return "ab" * 32  # 64 hex characters: passwords, tokens, secrets, keys


def _substitute(value: str) -> str:
    def repl(m: re.Match[str]) -> str:
        name, op, arg = m.group(1), m.group(2), m.group(3)
        if op in (":-", "-"):
            return arg  # the variable is unset in the test: the default applies
        return _dummy(name)  # ${NAME} and ${NAME:?message}

    return _REF.sub(repl, value)


def compose_env(service: str) -> dict[str, str]:
    """The resolved container environment of a compose service (anchors are already merged by
    YAML; `${...}` are substituted)."""
    raw = SERVICES[service].get("environment") or {}
    if isinstance(raw, list):
        raw = dict(item.split("=", 1) for item in raw)
    return {str(k): _substitute(str(v)) for k, v in raw.items()}


def compose_volumes(service: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for item in SERVICES[service].get("volumes") or []:
        parts = str(item).split(":")
        if len(parts) >= 2:
            out.append((parts[0], parts[1]))
    return out


def _jwks() -> str:
    pub = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )
    x = base64.urlsafe_b64encode(pub).rstrip(b"=").decode()
    key = {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": "k1", "alg": "EdDSA", "use": "sig"}
    return json.dumps({"keys": [key]})


def _map_container_paths(service: str, env: dict[str, str], root: Path) -> dict[str, str]:
    """Replace container paths of the service's bind mounts by temp paths (a valid public JWKS
    for `.json` files, an empty directory otherwise)."""
    out = dict(env)
    for i, (_host, container) in enumerate(compose_volumes(service)):
        target = root / f"mount{i}"
        if container.endswith(".json"):
            target.write_text(_jwks(), encoding="utf-8")
        else:
            target.mkdir()
        for k, v in out.items():
            if v == container or v.startswith(container + "/"):
                out[k] = str(target) + v[len(container) :]
    return out


@pytest.fixture
def empty_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """No environment variable, and a working directory without a .env file."""
    for key in list(os.environ):
        monkeypatch.delenv(key, raising=False)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    assert not (cwd / ".env").exists()
    return tmp_path


def _apply(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for k, v in env.items():
        monkeypatch.setenv(k, v)


def _mcp_env(world: Path) -> dict[str, str]:
    return _map_container_paths("commerce-mcp", compose_env("commerce-mcp"), world)


def _mcp_settings_module() -> Any:
    return importlib.import_module("commerce_mcp.settings")


def _load_mcp_settings() -> Any:
    mod = _mcp_settings_module()
    mod.get_mcp_settings.cache_clear()
    return mod.McpSettings()


def _start_mcp(monkeypatch: pytest.MonkeyPatch) -> Any:
    settings = _load_mcp_settings()
    return _isolated_import(monkeypatch, "commerce_mcp.asgi").build_app(settings)


def _isolated_import(monkeypatch: pytest.MonkeyPatch, name: str) -> Any:
    monkeypatch.delitem(sys.modules, name, raising=False)
    mod = importlib.import_module(name)
    monkeypatch.delitem(sys.modules, name, raising=False)
    return mod


# ---------------------------------------------------------------- B: commerce-mcp


def test_mcp_compose_env_has_no_app_database_or_valkey() -> None:
    env = compose_env("commerce-mcp")
    assert "DATABASE_URL" not in env
    assert "VALKEY_URL" not in env
    assert env["MCP_DATABASE_URL"].startswith("postgresql+asyncpg://mcp_app:")


def test_mcp_settings_load_from_exactly_the_compose_env(
    empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _apply(monkeypatch, _mcp_env(empty_world))
    s = _load_mcp_settings()
    assert s.mcp_database_url.get_secret_value().startswith("postgresql+asyncpg://mcp_app:")
    assert s.mcp_service_token.get_secret_value() == "ab" * 32
    assert s.logistics_url == "http://logistics-mock:8070"
    assert "commerce-mcp:8080" in s.mcp_allowed_hosts
    assert s.mcp_auto_execute_actions == frozenset()
    assert s.erp_adapter == "fake"  # the compose default (ERP_ADAPTER unset on the host)


def test_mcp_settings_have_only_the_fields_commerce_mcp_uses() -> None:
    fields = set(_mcp_settings_module().McpSettings.model_fields)
    assert not fields & set(FORBIDDEN_MCP_FIELDS)
    # every field commerce-mcp reads today (asgi.build_app, create_app, logging)
    assert {
        "mcp_database_url",
        "mcp_service_token",
        "mcp_allowed_hosts",
        "mcp_auto_execute_actions",
        "logistics_url",
        "erp_adapter",
        "erp_fake_seed_dir",
        "approval_verify_keys_file",
        "odoo_url",
        "odoo_db",
        "odoo_api_key_file",
        "log_level",
    } <= fields


def test_mcp_settings_ignore_an_app_database_url_in_the_environment(
    empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _apply(monkeypatch, _mcp_env(empty_world))
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://app:x@h/db")
    monkeypatch.setenv("VALKEY_URL", "redis://:x@h:6379/1")
    s = _load_mcp_settings()
    assert not hasattr(s, "database_url")
    assert not hasattr(s, "valkey_url")


def test_every_required_mcp_field_is_defined_by_the_compose_service() -> None:
    env = compose_env("commerce-mcp")
    required = {
        name.upper()
        for name, f in _mcp_settings_module().McpSettings.model_fields.items()
        if f.is_required()
    }
    assert "MCP_DATABASE_URL" in required
    missing = {name for name in required if name not in env}
    assert not missing, (
        f"required by McpSettings but not defined by compose commerce-mcp: {missing}"
    )


def test_build_app_starts_from_the_compose_env(
    empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from starlette.applications import Starlette

    _apply(monkeypatch, _mcp_env(empty_world))
    settings = _load_mcp_settings()
    asgi = _isolated_import(monkeypatch, "commerce_mcp.asgi")  # builds `app` at import
    assert isinstance(asgi.app, Starlette)
    assert isinstance(asgi.build_app(settings), Starlette)


@pytest.mark.parametrize("missing", ["MCP_DATABASE_URL", "MCP_SERVICE_TOKEN", "LOGISTICS_URL"])
def test_mcp_start_guards_still_refuse(
    missing: str, empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _mcp_env(empty_world)
    del env[missing]
    _apply(monkeypatch, env)
    # refused either when the settings load or when the app is built; never silently started
    with pytest.raises((ValidationError, RuntimeError)):
        _start_mcp(monkeypatch)


def test_mcp_empty_service_token_is_refused(
    empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _mcp_env(empty_world)
    env["MCP_SERVICE_TOKEN"] = ""
    _apply(monkeypatch, env)
    with pytest.raises((ValidationError, RuntimeError)):
        _start_mcp(monkeypatch)


def test_mcp_missing_database_url_fails_in_the_settings_class(
    empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _mcp_env(empty_world)
    del env["MCP_DATABASE_URL"]
    _apply(monkeypatch, env)
    with pytest.raises(ValidationError) as err:
        _load_mcp_settings()
    assert "postgresql" not in str(err.value)  # no credentials in validation errors


def test_odoo_adapter_without_url_or_key_refuses(
    empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _mcp_env(empty_world)
    env["ERP_ADAPTER"] = "odoo"  # the compose service passes no ODOO_URL and mounts no key
    _apply(monkeypatch, env)
    with pytest.raises((ValidationError, RuntimeError)):
        _start_mcp(monkeypatch)


def test_commerce_mcp_does_not_import_the_shared_settings() -> None:
    offenders: list[str] = []
    for path in (REPO / "services" / "commerce-mcp" / "src").rglob("*.py"):
        tree = ast.parse(path.read_text("utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "common.config":
                offenders.append(f"{path.relative_to(REPO)}:{node.lineno}")
            if isinstance(node, ast.Import):
                offenders += [
                    f"{path.relative_to(REPO)}:{node.lineno}"
                    for a in node.names
                    if a.name == "common.config"
                ]
    assert not offenders, f"commerce-mcp imports common.config: {offenders}"


def test_packages_commerce_mcp_runs_take_no_shared_settings() -> None:
    """erp_gateway and policy (used by commerce-mcp at runtime) do not import common.config, so
    the McpSettings values reach them as plain arguments (URL, key, client)."""
    offenders: list[str] = []
    for pkg in ("erp_gateway", "policy"):
        for path in (REPO / "packages" / pkg / "src").rglob("*.py"):
            if "common.config" in path.read_text("utf-8"):
                offenders.append(str(path.relative_to(REPO)))
    assert not offenders, offenders


# ---------------------------------------------------------------- D: api and worker mirror


def _load_settings(service: str, world: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from common.config import Settings, get_settings

    get_settings.cache_clear()
    _apply(monkeypatch, compose_env(service))
    return Settings()  # pyright: ignore[reportCallIssue]


@pytest.mark.parametrize("service", ["api", "worker"])
def test_app_settings_load_from_exactly_the_compose_env(
    service: str, empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = _load_settings(service, empty_world, monkeypatch)
    # gate fix 1 (F3): the worker connects as `app_worker` (the role its checkpointer and the
    # durable-run tests use); M5.4a (m5b-plan §2.8): the api as `app_api`, `app` stays the owner
    role = {"api": "app_api", "worker": "app_worker"}[service]
    assert s.database_url.get_secret_value().startswith(f"postgresql+asyncpg://{role}:")
    assert s.valkey_url.get_secret_value().endswith("/1")
    assert s.email_webhook_secret is not None
    assert len(s.email_webhook_secret.get_secret_value().encode()) >= 32


@pytest.mark.parametrize("service", ["api", "worker"])
@pytest.mark.parametrize("missing", ["DATABASE_URL", "VALKEY_URL"])
def test_app_settings_refuse_without_database_or_valkey(
    service: str, missing: str, empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from common.config import Settings, get_settings

    get_settings.cache_clear()
    env = compose_env(service)
    del env[missing]
    _apply(monkeypatch, env)
    with pytest.raises(ValidationError):
        Settings()  # pyright: ignore[reportCallIssue]


def test_api_app_starts_from_the_compose_env(
    empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI

    from api.app import create_app

    settings = _load_settings("api", empty_world, monkeypatch)
    assert isinstance(create_app(settings), FastAPI)


def test_the_worker_database_url_uses_role_app_worker_and_the_api_uses_app_api() -> None:
    """Gate fix 1, F3: a worker running as `app` could read what only `app_worker` may.
    M5.4a (m5b-plan §2.8): the api runs as `app_api`; `app` is the owner only."""
    assert compose_env("worker")["DATABASE_URL"].startswith("postgresql+asyncpg://app_worker:")
    assert compose_env("api")["DATABASE_URL"].startswith("postgresql+asyncpg://app_api:")
    worker_password = compose_env("worker")["DATABASE_URL"].split("@")[0].split(":")[-1]
    checkpoint_password = compose_env("worker")["CHECKPOINT_DATABASE_URL"].split("@")[0]
    assert checkpoint_password.endswith(worker_password)  # one role, one password


def test_worker_has_the_checkpoint_database_and_the_api_does_not() -> None:
    assert compose_env("worker")["CHECKPOINT_DATABASE_URL"].startswith("postgresql://app_worker:")
    assert "CHECKPOINT_DATABASE_URL" not in compose_env("api")


def test_worker_startup_inputs_from_the_compose_env(
    empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What worker.main.on_startup reads from settings, resolved from the compose env only."""
    from agent.llm.router import build_runtime_router
    from agent.tools.mcp_http import McpHttpToolCaller
    from common.storage import S3ObjectStore
    from common.time import calendar_from_settings

    s = _load_settings("worker", empty_world, monkeypatch)
    assert s.checkpoint_database_url is not None  # on_startup raises RuntimeError otherwise
    assert s.checkpoint_database_url.get_secret_value().startswith("postgresql://app_worker:")
    assert s.mcp_url == "http://commerce-mcp:8080/mcp"
    assert s.mcp_service_token is not None
    McpHttpToolCaller(s.mcp_url, s.mcp_service_token)
    S3ObjectStore.from_settings(s)
    calendar_from_settings(s)
    build_runtime_router(s, cassette_root=REPO / "evals" / "cassettes")  # must not raise
    from common.config import get_settings
    from worker.main import build_redis_settings

    get_settings.cache_clear()
    assert build_redis_settings().host == "valkey"


# ---------------------------------------------------------------- E: other M5 settings


@pytest.mark.parametrize("service", ["api", "worker"])
def test_model_settings_from_the_compose_env_are_startable_and_live_is_off(
    service: str, empty_world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default container mode (owner ruling 2026-12-19): replay of committed cassettes, live
    opt-in off, no ledger path, no API key."""
    from agent.llm.router import build_runtime_router

    s = _load_settings(service, empty_world, monkeypatch)
    assert s.model_mode == "replay"
    assert s.runtime_live_models is False
    assert s.runtime_ledger_path is None
    assert s.anthropic_api_key is None
    build_runtime_router(s, cassette_root=REPO / "evals" / "cassettes")


@pytest.mark.parametrize("service", ["api", "worker"])
def test_compose_never_enables_live_models_without_a_ledger_path(service: str) -> None:
    """If a compose service lets MODEL_MODE or RUNTIME_LIVE_MODELS through, the live-mode needs
    (RUNTIME_LEDGER_PATH) must come with it; otherwise the service would refuse to start."""
    env = compose_env(service)
    if "MODEL_MODE" in env and env["MODEL_MODE"] == "live":
        assert "RUNTIME_LEDGER_PATH" in env
    if service == "worker" and env.get("MODEL_MODE") == "replay":  # the api builds no router
        assert "CASSETTE_DIR" in env
