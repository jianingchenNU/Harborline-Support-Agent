"""What the compose services are deployed with, as the tests exercise it (owner ruling R6).

Ruling R6 (quoted): "Finding 3 (worker connects as app, not app_worker) is the third case of
'tested one way, deployed another' in this project. After fixing it, add a test that every
compose service's database role and model settings are the ones the tests exercise, so a
mismatch fails make check."

ONE table, read from both sides:
- `tests/unit/tooling/test_compose_matches_tested.py` derives the same facts from
  `infra/compose.dev.yml` and asserts equality;
- the fixtures that connect to the dev Postgres (`fakes.intake_env.IntakeEnv`,
  `fakes.durable_env.DurableEnv`) and the settings the fixtures build (`make_settings`) take
  their roles and model settings from here and refuse (`check_role`) a connection as any other
  role.
Changing a role or a model setting on either side without the other fails `make check`.
"""

from __future__ import annotations

import re
from typing import Any

# service -> {environment variable naming a database -> the role it connects as}
DB_ROLES: dict[str, dict[str, str]] = {
    "api": {"DATABASE_URL": "app_api"},  # M5.4a: the api runtime role (owner `app` is not one)
    "worker": {"DATABASE_URL": "app_worker", "CHECKPOINT_DATABASE_URL": "app_worker"},
    "commerce-mcp": {"MCP_DATABASE_URL": "mcp_app"},
    "logistics-mock": {"LOGISTICS_DATABASE_URL": "logistics"},
    "langfuse-worker": {"DATABASE_URL": "langfuse"},
    "langfuse-web": {"DATABASE_URL": "langfuse"},
}
# Host-side connections that are not a compose service: the schema owner `app` (migrations,
# scripts/users.py, fixture setup). It is no longer what the api runs as (M5.4a, plan §2.8).
HOST_ONLY_ROLES: dict[str, dict[str, str]] = {"owner": {"DATABASE_URL": "app"}}
# The services whose database role the tests connect as (the others are third-party or a mock
# no test of this repository opens a connection to).
TESTED_SERVICES: tuple[str, ...] = ("api", "worker", "commerce-mcp")

# service -> {setting variable -> its default in the compose file}
MODEL_SETTINGS: dict[str, dict[str, str]] = {
    "api": {"MODEL_MODE": "replay", "RUNTIME_LIVE_MODELS": "false", "ERP_ADAPTER": "fake"},
    "worker": {"MODEL_MODE": "replay", "RUNTIME_LIVE_MODELS": "false", "ERP_ADAPTER": "fake"},
    "commerce-mcp": {"ERP_ADAPTER": "fake"},
}

_ROLE = re.compile(r"^[a-z+]+://([^:@/]+)[:@]")


def role_of(url: str) -> str:
    match = _ROLE.match(url)
    if match is None:
        raise ValueError("not a database URL with a user name")
    return match.group(1)


def check_role(service: str, variable: str, url: str) -> None:
    """The fixtures call this before they connect: the role of `url` must be the deployed one."""
    expected = {**DB_ROLES, **HOST_ONLY_ROLES}[service][variable]
    actual = role_of(url)
    if actual != expected:
        raise AssertionError(
            f"the tests connect to the {service} database ({variable}) as {actual!r}, "
            f"but the deployed service uses {expected!r} (tests/fakes/deployed.py)"
        )


def checked_url(secret: Any, service: str, variable: str) -> str:
    """The URL of a `SecretStr` setting, after `check_role`: every fixture reads a Postgres
    URL through this (or calls `check_role` itself); `tests/unit/tooling/test_fixture_roles.py`
    fails for a fixture that does not."""
    url = str(secret.get_secret_value())
    check_role(service, variable, url)
    return url


def settings_values(service: str = "api") -> dict[str, object]:
    """The model-related `Settings` values of a service as the fixtures build them."""
    values = MODEL_SETTINGS[service]
    return {
        "model_mode": values["MODEL_MODE"],
        "runtime_live_models": values["RUNTIME_LIVE_MODELS"] == "true",
        "erp_adapter": values["ERP_ADAPTER"],
    }
