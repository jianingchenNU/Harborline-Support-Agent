# ruff: noqa: S603, S607
"""M5.2a (static): commerce-mcp as a compose service; the worker reaches it by MCP_URL.

Owner notes. M5 note: "commerce-mcp runs as a compose service before any runtime tool call"
(M5.2a lands before M5.2 wires runtime calls). Carry-over at M5 start: "commerce-mcp as compose
service (role mcp_app, startup guards intact)." Ruling C: checkpoints (schema lg_checkpoints) -
mcp_app has no access; CHECKPOINT_DATABASE_URL is worker-only. M5b approver-auth direction: the
token signing key is readable by the API only; worker and commerce-mcp get only the JWKS
(public keys).

Required (the names and values the implementation must use):
- service `commerce-mcp`, build dockerfile `services/commerce-mcp/Dockerfile` (context = repo),
  `restart: unless-stopped`, no profile, one port `127.0.0.1:${MCP_PORT...}:<container port>`,
  a healthcheck on `/healthz`, depends_on postgres healthy.
- environment: `MCP_DATABASE_URL` = `postgresql+asyncpg://mcp_app:${MCP_APP_DB_PASSWORD...}@postgres...`,
  `MCP_SERVICE_TOKEN` = `${MCP_SERVICE_TOKEN:?...}`, `MCP_ALLOWED_HOSTS` accepting the Host header
  `commerce-mcp:<port>` (JSON list), `LOGISTICS_URL` non-empty, `APPROVAL_VERIFY_KEYS_FILE` = the
  container path of a read-only bind mount of the public JWKS only.
- worker: `MCP_URL` = `http://commerce-mcp:<container port>/mcp`, `MCP_SERVICE_TOKEN`, depends_on
  commerce-mcp service_healthy. api: no MCP_SERVICE_TOKEN, no MCP_URL.
- `.env.example`: `MCP_PORT=<port>` and an active `MCP_SERVICE_TOKEN=__GENERATE__`;
  scripts/dev_env.sh produces both.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from fakes.compose_env import env_of

REPO = Path(__file__).resolve().parents[3]
COMPOSE_TEXT = (REPO / "infra" / "compose.dev.yml").read_text(encoding="utf-8")
SERVICES: dict[str, Any] = yaml.safe_load(COMPOSE_TEXT)["services"]
ENV_EXAMPLE = (REPO / ".env.example").read_text(encoding="utf-8")
SCRIPT = REPO / "scripts" / "dev_env.sh"

APP_PASSWORD_VAR = re.compile(r"(?<![A-Z_])APP_DB_PASSWORD")

FORBIDDEN_ENV = (
    "CHECKPOINT_DATABASE_URL",
    "DATABASE_URL",
    "APP_DB_PASSWORD",
    "APP_WORKER_DB_PASSWORD",
    "MCP_DB_PASSWORD",
    "MCP_MIGRATE_DATABASE_URL",
    "APPROVAL_SIGNING_KEY_FILE",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "RUNTIME_LIVE_MODELS",
    "MODEL_MODE",
    "VALKEY_URL",
    "S3_SECRET_KEY",
    "EMAIL_WEBHOOK_SECRET",
)


def _svc() -> dict[str, Any]:
    assert "commerce-mcp" in SERVICES, "compose.dev.yml has no commerce-mcp service (M5.2a)"
    return SERVICES["commerce-mcp"]


def _env(name: str) -> dict[str, str]:
    env = SERVICES[name].get("environment") or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env)
    return {k: str(v) for k, v in env.items()}


def _container_port() -> int:
    ports = _svc().get("ports") or []
    assert len(ports) == 1, "exactly one published port"
    m = re.fullmatch(r"127\.0\.0\.1:\$\{MCP_PORT(?::[-?][^}]*)?\}:(\d+)", str(ports[0]))
    assert m, f"port must be 127.0.0.1:${{MCP_PORT...}}:<container port>, got {ports[0]!r}"
    return int(m[1])


def _dotenv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
        if m:
            out[m[1]] = m[2]
    return out


# --- the service -----------------------------------------------------------------------------
def test_service_is_built_from_the_commerce_mcp_dockerfile() -> None:
    build = _svc().get("build")
    assert build, "commerce-mcp is built from this repo"
    assert build["dockerfile"] == "services/commerce-mcp/Dockerfile"
    assert (REPO / "services" / "commerce-mcp" / "Dockerfile").is_file()
    assert "profiles" not in _svc(), "no profile: the worker depends on it"


def test_service_restarts_and_binds_to_loopback_with_the_port_from_env() -> None:
    assert _svc().get("restart") == "unless-stopped"
    assert 1024 <= _container_port() <= 65535
    assert "${MCP_PORT" in COMPOSE_TEXT


def test_service_has_a_healthcheck_on_healthz() -> None:
    hc = _svc().get("healthcheck")
    assert hc
    assert "healthz" in json.dumps(hc["test"])
    assert str(_container_port()) in json.dumps(hc["test"])
    assert hc.get("retries")
    assert hc.get("interval")
    assert hc.get("timeout")


def test_service_waits_for_postgres_only() -> None:
    dep = _svc().get("depends_on") or {}
    assert dep["postgres"]["condition"] == "service_healthy"
    for name, cfg in dep.items():
        if name == "odoo":  # M5.2a follow-up: waits for Odoo only when it runs (required: false)
            assert cfg == {"condition": "service_healthy", "required": False}
            continue
        assert "profiles" not in SERVICES[name], f"{name} is profile-gated; commerce-mcp is not"


# --- least privilege -------------------------------------------------------------------------
def test_database_role_is_the_runtime_role_never_the_schema_owner_or_app() -> None:
    url = _env("commerce-mcp").get("MCP_DATABASE_URL", "")
    assert url.startswith("postgresql+asyncpg://mcp_app:${MCP_APP_DB_PASSWORD"), url
    # M6.4: the name is `${HARBORLINE_DB_NAME:-harborline}`; resolved with neither demo variable
    assert env_of("commerce-mcp")["MCP_DATABASE_URL"].endswith("@postgres:5432/harborline")
    assert not re.search(r"://(mcp|app|app_worker|postgres):", url)


def test_service_holds_no_app_checkpoint_owner_signing_or_model_credentials() -> None:
    env = _env("commerce-mcp")
    for key in FORBIDDEN_ENV:
        assert key not in env, f"commerce-mcp must not get {key}"
    assert not any("API_KEY" in k for k in env if k != "ODOO_API_KEY_FILE")
    block = json.dumps(_svc())
    for needle in ("app_worker", "lg_checkpoints", "signing_key"):
        assert needle not in block, f"{needle} appears in the commerce-mcp definition"
    assert not APP_PASSWORD_VAR.search(block), "the app role's password is not for commerce-mcp"


def test_app_password_pattern_matches_only_the_apps_own_variable() -> None:
    assert APP_PASSWORD_VAR.search("${APP_DB_PASSWORD}")
    assert APP_PASSWORD_VAR.search("app:${APP_DB_PASSWORD:?x}@")
    assert not APP_PASSWORD_VAR.search("${MCP_APP_DB_PASSWORD}")
    assert not APP_PASSWORD_VAR.search("mcp_app:${MCP_APP_DB_PASSWORD:?run make env}@")
    assert "<<" not in _svc().get("environment", {}), "no shared env anchor with api/worker"


def test_service_does_not_inherit_the_api_environment() -> None:
    assert set(_env("commerce-mcp")) <= {
        "ENVIRONMENT", "MCP_DATABASE_URL", "MCP_SERVICE_TOKEN", "MCP_ALLOWED_HOSTS",
        "MCP_AUTO_EXECUTE_ACTIONS", "LOGISTICS_URL", "ERP_ADAPTER", "ERP_FAKE_SEED_DIR",
        "APPROVAL_VERIFY_KEYS_FILE", "ODOO_URL", "ODOO_DB", "ODOO_API_KEY_FILE",
        "LOG_LEVEL", "BUSINESS_TZ", "OTEL_EXPORTER", "OTEL_EXPORTER_OTLP_ENDPOINT",
        "MCP_ODOO_URL", "HOME",  # M5.2a follow-up: in-network Odoo address, HOME of the host uid
        "HARBORLINE_FIXED_NOW",  # M6.4: the demo clock, only with ERP_ADAPTER=fake; no MODEL_MODE
    }  # fmt: skip


def test_startup_guards_inputs_are_present() -> None:
    env = _env("commerce-mcp")
    assert env["MCP_SERVICE_TOKEN"].startswith("${MCP_SERVICE_TOKEN:?"), "no default token"
    assert env.get("LOGISTICS_URL", "").startswith("http")
    assert env.get("ERP_ADAPTER")
    hosts = json.loads(env["MCP_ALLOWED_HOSTS"])
    assert f"commerce-mcp:{_container_port()}" in hosts or "commerce-mcp:*" in hosts
    auto = env.get("MCP_AUTO_EXECUTE_ACTIONS", "")
    assert auto in ("", "${MCP_AUTO_EXECUTE_ACTIONS:-}"), "no token-free write by default"


def test_only_the_public_jwks_reaches_the_service() -> None:
    env = _env("commerce-mcp")
    target = env["APPROVAL_VERIFY_KEYS_FILE"]
    volumes = [str(v) for v in _svc().get("volumes") or []]
    assert volumes, "the JWKS is bind-mounted"
    mounts = [v for v in volumes if v.split(":")[1:2] == [target]]
    assert len(mounts) == 1, volumes
    assert mounts[0].endswith(":ro")
    assert "approval_verify_keys.json" in mounts[0]
    for v in volumes:
        assert "approval_signing_key" not in v
        assert not re.search(r"\.secrets/?:", v), "never the whole secrets directory"


# --- worker and api --------------------------------------------------------------------------
def test_worker_reaches_commerce_mcp_by_url_and_token() -> None:
    env = _env("worker")
    assert env.get("MCP_URL") == f"http://commerce-mcp:{_container_port()}/mcp"
    assert env.get("MCP_SERVICE_TOKEN", "").startswith("${MCP_SERVICE_TOKEN:?")
    assert _env("commerce-mcp")["MCP_SERVICE_TOKEN"] == env["MCP_SERVICE_TOKEN"]


def test_worker_waits_for_commerce_mcp_healthy() -> None:
    dep = SERVICES["worker"]["depends_on"]
    assert dep["commerce-mcp"]["condition"] == "service_healthy"
    assert dep["postgres"]["condition"] == "service_healthy"
    assert dep["valkey"]["condition"] == "service_healthy"


def test_api_gets_neither_the_service_token_nor_the_url() -> None:
    env = _env("api")
    assert "MCP_SERVICE_TOKEN" not in env
    assert "MCP_URL" not in env
    assert "commerce-mcp" not in (SERVICES["api"].get("depends_on") or {})


def test_worker_has_no_signing_key_and_the_checkpoint_url_stays_worker_only() -> None:
    assert "APPROVAL_SIGNING_KEY_FILE" not in _env("worker")
    assert "CHECKPOINT_DATABASE_URL" in _env("worker")
    assert "CHECKPOINT_DATABASE_URL" not in _env("api")


# --- .env.example and the generator ------------------------------------------------------------
def test_env_example_names_the_port_and_generates_the_service_token() -> None:
    values = _dotenv(ENV_EXAMPLE)
    assert re.fullmatch(r"\d{4,5}", values.get("MCP_PORT", "")), "MCP_PORT=<host port>"
    assert values.get("MCP_SERVICE_TOKEN") == "__GENERATE__", "active line, not commented"
    assert "MCP_URL" not in values or values["MCP_URL"].startswith("http://127.0.0.1:")
    ports = [v for k, v in values.items() if k.endswith("_PORT") and k != "MCP_PORT"]
    assert values["MCP_PORT"] not in ports, "host port clashes with another service"


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_dev_env_generates_a_distinct_service_token_and_the_port(tmp_path: Path) -> None:
    env_file = tmp_path / "scratch.env"
    env_file.write_text("", encoding="utf-8")
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmpdir),
           "ENV_FILE": str(env_file)}  # fmt: skip
    assert shutil.which("uv", path=env["PATH"]) is None
    res = subprocess.run(["bash", str(SCRIPT)], cwd=REPO, env=env, capture_output=True,
                         text=True, timeout=60, check=False)  # fmt: skip
    assert res.returncode == 0, res.stderr
    values = _dotenv(env_file.read_text(encoding="utf-8"))
    token = values["MCP_SERVICE_TOKEN"]
    assert re.fullmatch(r"[0-9a-f]{64}", token)
    assert token not in res.stdout + res.stderr
    assert token not in {v for k, v in values.items() if k != "MCP_SERVICE_TOKEN"}
    assert values["MCP_PORT"].isdigit()
