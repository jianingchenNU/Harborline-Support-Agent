"""Owner ruling R6: every compose service's database role and model settings are the ones the
tests exercise (the third "tested one way, deployed another" after the worker ran as `app`).

Ruling (quoted): "add a test that every compose service's database role and model settings are
the ones the tests exercise, so a mismatch fails make check."

`tests/fakes/deployed.py` is the single table. This test derives the same facts from
`infra/compose.dev.yml` (every `*DATABASE_URL` of every service, and the `MODEL_MODE`,
`RUNTIME_LIVE_MODELS`, `ERP_ADAPTER` defaults) and requires equality; the fixtures that open
database connections and build settings read the table too (`IntakeEnv.open`, `DurableEnv.open`
and `worker_dsn` refuse another role, `make_settings` takes the model settings from it).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from fakes import deployed, durable_env, intake_env

COMPOSE = Path(__file__).resolve().parents[3] / "infra" / "compose.dev.yml"
SERVICES: dict[str, Any] = yaml.safe_load(COMPOSE.read_text("utf-8"))["services"]
MODEL_VARS = ("MODEL_MODE", "RUNTIME_LIVE_MODELS", "ERP_ADAPTER")
DEFAULT = re.compile(r"^\$\{[A-Z_]+:-([^}]*)\}$")


def environment(service: str) -> dict[str, str]:
    raw = SERVICES[service].get("environment") or {}
    if isinstance(raw, list):
        raw = dict(item.split("=", 1) for item in raw)
    return {str(k): str(v) for k, v in raw.items()}


def roles_of_compose() -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for service in SERVICES:
        roles: dict[str, str] = {}
        for name, value in environment(service).items():
            if name.endswith("DATABASE_URL"):
                match = re.match(r"^[a-z+]+://([^:@/]+):", value)
                assert match, f"{service}.{name}: no user name in the URL"
                roles[name] = match.group(1)
        if roles:
            found[service] = roles
    return found


def model_defaults_of_compose() -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for service in SERVICES:
        values: dict[str, str] = {}
        for name in MODEL_VARS:
            value = environment(service).get(name)
            if value is None:
                continue
            match = DEFAULT.match(value)
            values[name] = match.group(1) if match else value
        if values:
            found[service] = values
    return found


def test_every_compose_database_role_is_in_the_table_and_the_table_has_nothing_else() -> None:
    assert roles_of_compose() == deployed.DB_ROLES


def test_the_worker_connects_as_app_worker_and_the_api_as_app_api() -> None:
    roles = roles_of_compose()
    assert roles["worker"] == {
        "DATABASE_URL": "app_worker",
        "CHECKPOINT_DATABASE_URL": "app_worker",
    }
    assert roles["api"] == {"DATABASE_URL": "app_api"}  # M5.4a, plan §2.8


def test_every_compose_model_setting_default_is_the_one_the_tests_exercise() -> None:
    assert model_defaults_of_compose() == deployed.MODEL_SETTINGS


def test_the_tested_services_are_services_of_the_compose_file() -> None:
    assert set(deployed.TESTED_SERVICES) <= set(SERVICES)
    assert set(deployed.TESTED_SERVICES) <= set(deployed.DB_ROLES)


def test_the_fixtures_read_the_table_not_a_copy_of_it() -> None:
    assert durable_env.deployed is deployed
    assert intake_env.deployed is deployed


def test_the_fixture_settings_carry_the_deployed_model_settings() -> None:
    settings = intake_env.make_settings()
    expected = deployed.settings_values("api")
    assert (settings.model_mode, settings.runtime_live_models, settings.erp_adapter) == (
        expected["model_mode"],
        expected["runtime_live_models"],
        expected["erp_adapter"],
    )


@pytest.mark.parametrize(
    ("service", "variable", "role"),
    [(s, v, r) for s, vars_ in deployed.DB_ROLES.items() for v, r in vars_.items()],
)
def test_the_connection_check_accepts_the_deployed_role_and_refuses_any_other(
    service: str, variable: str, role: str
) -> None:
    deployed.check_role(service, variable, f"postgresql+asyncpg://{role}:pw@h:5432/db")
    with pytest.raises(AssertionError, match="deployed service uses"):
        deployed.check_role(service, variable, "postgresql+asyncpg://somebody_else:pw@h/db")
