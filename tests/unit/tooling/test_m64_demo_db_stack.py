# ruff: noqa: PT018, E501
"""M6.4, owner ruling 2026-12-21 (make demo on its own database): compose and Makefile.

Compose: the database name in the URLs of api, worker (both), commerce-mcp and logistics-mock is
`${HARBORLINE_DB_NAME:-harborline}` and the Valkey database number of api and worker is
`${HARBORLINE_VALKEY_DB:-1}`. With neither variable set every resolved value is today's; with the
demo values they point at `harborline_demo` and Valkey database 2; no other service changes.

Makefile `demo`, in this order: start postgres, valkey, minio, mailpit and the TEI services; stop
api, worker, commerce-mcp, logistics-mock; `scripts/demo_db.py template`; `scripts/demo_db.py
reset`; start the stack with HARBORLINE_DB_NAME=harborline_demo HARBORLINE_VALKEY_DB=2 (and the
replay / fake ERP / fixed clock settings); recreate commerce-mcp the same way; issue the token and
run the driver through `scripts/demo_db.py run --` (the demo database). `make up` afterwards is
the dev stack again: nothing but `demo` sets the two variables.
"""

from __future__ import annotations

import re

import pytest

from fakes.compose_env import COMPOSE_TEXT, SERVICES, env_of
from fakes.m64_env import REPO, expand, makefile_recipes

DEMO_HOST = {"HARBORLINE_DB_NAME": "harborline_demo", "HARBORLINE_VALKEY_DB": "2"}
URL_KEYS = {
    "api": ["DATABASE_URL"],
    "worker": ["DATABASE_URL", "CHECKPOINT_DATABASE_URL"],
    "commerce-mcp": ["MCP_DATABASE_URL"],
    "logistics-mock": ["LOGISTICS_DATABASE_URL"],
}
DB_PATH = re.compile(r"@postgres:5432/([A-Za-z0-9_${}:\-]+)$")


@pytest.mark.parametrize(("service", "key"), [(s, k) for s, ks in URL_KEYS.items() for k in ks])
def test_the_database_name_is_a_variable_defaulting_to_the_dev_database(
    service: str, key: str
) -> None:
    raw = SERVICES[service]["environment"]
    raw = dict(x.split("=", 1) for x in raw) if isinstance(raw, list) else raw
    assert str(raw[key]).endswith("@postgres:5432/${HARBORLINE_DB_NAME:-harborline}"), raw[key]
    assert DB_PATH.search(env_of(service)[key]).group(1) == "harborline"  # type: ignore[union-attr]
    assert DB_PATH.search(env_of(service, DEMO_HOST)[key]).group(1) == "harborline_demo"  # type: ignore[union-attr]


@pytest.mark.parametrize("service", ["api", "worker"])
def test_the_valkey_database_is_a_variable_defaulting_to_one(service: str) -> None:
    raw = SERVICES[service]["environment"]
    raw = dict(x.split("=", 1) for x in raw) if isinstance(raw, list) else raw
    assert "VALKEY_URL" in env_of(service) or "VALKEY_URL" in raw
    assert env_of(service)["VALKEY_URL"].endswith("/1")
    assert env_of(service, DEMO_HOST)["VALKEY_URL"].endswith("/2")
    assert "${HARBORLINE_VALKEY_DB:-1}" in COMPOSE_TEXT


def test_with_no_variable_set_the_resolved_environment_is_the_dev_one() -> None:
    """Defaults give today's values: the full resolved environment of every service, with
    the two variables unset or set to the dev values, is identical."""
    dev = {"HARBORLINE_DB_NAME": "harborline", "HARBORLINE_VALKEY_DB": "1"}
    for service in SERVICES:
        assert env_of(service) == env_of(service, dev), service


def test_with_the_demo_values_only_the_database_name_and_valkey_number_change() -> None:
    changed: dict[str, dict[str, tuple[str, str]]] = {}
    for service in SERVICES:
        before, after = env_of(service), env_of(service, DEMO_HOST)
        diff = {k: (before.get(k, ""), after.get(k, "")) for k in set(before) | set(after)
                if before.get(k) != after.get(k)}  # fmt: skip
        if diff:
            changed[service] = diff
    assert set(changed) == {"api", "worker", "commerce-mcp", "logistics-mock"}, set(changed)
    for service, diff in changed.items():
        for key, (old, new) in diff.items():
            assert key.endswith("DATABASE_URL") or key == "VALKEY_URL", (service, key)
            if key == "VALKEY_URL":
                assert (old[:-1], new[-1]) == (new[:-1], "2") and old.endswith("/1")
            else:
                assert old.replace("/harborline", "/harborline_demo") == new, (service, key)
    assert set(changed["commerce-mcp"]) == {"MCP_DATABASE_URL"}
    assert set(changed["logistics-mock"]) == {"LOGISTICS_DATABASE_URL"}
    assert set(changed["api"]) == {"DATABASE_URL", "VALKEY_URL"}
    assert set(changed["worker"]) == {"DATABASE_URL", "CHECKPOINT_DATABASE_URL", "VALKEY_URL"}


def test_odoo_langfuse_and_bootstrap_do_not_read_the_variables() -> None:
    for service in ("odoo", "pg-bootstrap", "langfuse-web", "langfuse-worker", "clickhouse"):
        if service in SERVICES:
            assert "HARBORLINE_DB_NAME" not in str(SERVICES[service]), service
            assert "HARBORLINE_VALKEY_DB" not in str(SERVICES[service]), service


def test_no_other_default_is_given_in_the_env_example() -> None:
    text = (REPO / ".env.example").read_text(encoding="utf-8")
    assert "HARBORLINE_DB_NAME" not in text and "HARBORLINE_VALKEY_DB" not in text


# --- Makefile -----------------------------------------------------------------------------------------
def demo_lines() -> list[str]:
    return expand("demo", makefile_recipes())


def first(pattern: str, lines: list[str], *, start: int = 0) -> int:
    for i, line in enumerate(lines[start:], start=start):
        if re.search(pattern, line):
            return i
    raise AssertionError(f"make demo has no line matching {pattern!r}:\n" + "\n".join(lines))


def test_make_demo_runs_its_steps_in_order() -> None:
    lines = demo_lines()
    infra = first(r"\bup -d\b.*\bpostgres\b", lines)
    stop = first(r"\bstop\b.*\bapi\b", lines, start=infra)
    template = first(r"scripts/demo_db\.py template\b", lines, start=stop)
    reset = first(r"scripts/demo_db\.py reset\b", lines, start=template)
    stack = first(r"HARBORLINE_DB_NAME=harborline_demo.*\bup -d\b", lines, start=reset)
    token = first(r"issue-token", lines, start=stack)
    driver = first(r"evals\.demo\.driver", lines, start=token)
    assert infra < stop < template < reset < stack < token < driver


def test_the_infrastructure_start_names_the_shared_services_and_tei_and_not_the_app() -> None:
    line = demo_lines()[first(r"\bup -d\b.*\bpostgres\b", demo_lines())]
    for service in ("postgres", "valkey", "minio", "mailpit", "tei-embed", "tei-rerank"):
        assert re.search(rf"\b{service}\b", line), service
    for service in ("api", "worker", "commerce-mcp", "logistics-mock", "odoo"):
        assert not re.search(rf"(?<![-\w]){service}\b", line.split("up -d", 1)[1]), service
    assert "--profile rag" in line and "--wait" in line


def test_the_app_services_are_stopped_before_the_database_is_recreated() -> None:
    lines = demo_lines()
    line = lines[first(r"\bstop\b.*\bapi\b", lines)]
    for service in ("api", "worker", "commerce-mcp", "logistics-mock"):
        assert re.search(rf"\b{service}\b", line), service
    assert not re.search(r"\bdown\b|\brm\b|\bkill\b|-v\b|--volumes", line)


def test_the_stack_comes_up_on_the_demo_database_with_the_demo_settings() -> None:
    lines = demo_lines()
    stack = lines[first(r"HARBORLINE_DB_NAME=harborline_demo.*\bup -d\b", lines)]
    for want in (
        "HARBORLINE_DB_NAME=harborline_demo",
        "HARBORLINE_VALKEY_DB=2",
        "HARBORLINE_FIXED_NOW=2026-12-08T10:00:00Z",
        "MODEL_MODE=replay",
        "ERP_ADAPTER=fake",
        "--build",
        "--wait",
    ):
        assert want in stack, want
    recreate = lines[first(r"commerce-mcp.*--force-recreate|--force-recreate.*commerce-mcp", lines)]
    assert "HARBORLINE_DB_NAME=harborline_demo" in recreate, "commerce-mcp keeps the demo database"
    assert "HARBORLINE_VALKEY_DB=2" in recreate


def test_only_the_demo_targets_set_the_two_variables() -> None:
    recipes = makefile_recipes()
    for variable in ("HARBORLINE_DB_NAME", "HARBORLINE_VALKEY_DB"):
        holders = [t for t, (_d, body) in recipes.items() if any(variable in x for x in body)]
        assert holders == ["demo", "demo-record", "demo-live"], (variable, holders)
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")
    for n, line in enumerate(makefile.splitlines(), 1):
        if "HARBORLINE_DB_NAME" in line and not line.startswith("\t"):
            assert line.lstrip().startswith("#"), f"Makefile:{n} sets the variable outside demo"


def test_the_token_and_the_driver_run_on_the_demo_database() -> None:
    lines = demo_lines()
    for pattern in (r"issue-token", r"evals\.demo\.driver"):
        line = lines[first(pattern, lines)]
        assert re.search(r"scripts/demo_db\.py run\b.*--\s", line), (
            f"not on the demo database: {line}"
        )
    assert not any(re.search(r"users\.py create", x) for x in lines), (
        "the demo supervisor is part of the template, not made in the recipe"
    )


def test_make_demo_echoes_no_credential_and_never_prints_the_stack_config() -> None:
    lines = demo_lines()
    for line in lines:
        assert not re.search(
            r"(echo|printf)\b[^\n]*(PASSWORD|DATABASE_URL|_URL\b|\$\$?\{?\w*(TOKEN|PAT|JWT|CRED))",
            line,
            re.I,
        ), line
        assert not re.search(r"\bconfig\b|printenv|\benv\s*$|\bset\s+-[a-z]*x|-W\b", line), line
        assert "POSTGRES_PASSWORD" not in line and "PGPASSWORD" not in line
    for forbidden in ("down -v", "rm -rf", "DELETE FROM", "TRUNCATE", "DROP DATABASE", "make seed"):
        assert forbidden not in "\n".join(lines), forbidden


def test_make_demo_refers_to_no_dev_database_name_outside_the_variable() -> None:
    for line in demo_lines():
        assert not re.search(r"/harborline(?![\w_])|HARBORLINE_DB_NAME=harborline(?!_demo)", line)


def test_the_demo_help_line_says_it_has_its_own_database() -> None:
    text = (REPO / "Makefile").read_text(encoding="utf-8")
    line = next(x for x in text.splitlines() if x.startswith("demo:"))
    assert "harborline_demo" in line or "own database" in line.lower()


# --- pg-bootstrap mounts its directory, not one file ---------------------------------------------
# A single-file bind of ./postgres/bootstrap.sql breaks when git or an editor replaces the file
# (new inode): the exited one-shot container cannot be started again. The directory is mounted.
# The single-file key mounts of api and commerce-mcp are an owner rule and stay (not pinned here).
def test_pg_bootstrap_mounts_the_directory_read_only() -> None:
    from fakes.compose_env import mounts_of

    mounts = mounts_of("pg-bootstrap")
    assert len(mounts) == 1, mounts
    (mount,) = mounts
    assert mount["source"] == "./postgres"
    assert mount["target"] == "/bootstrap"
    assert mount["read_only"] is True
    for forbidden in ("bootstrap.sql:", ".sql"):
        assert forbidden not in mount["source"], "no single-file mount"


def test_pg_bootstrap_runs_the_script_from_the_mounted_directory_with_on_error_stop() -> None:
    entry = SERVICES["pg-bootstrap"]["entrypoint"]
    assert entry == ["psql", "-v", "ON_ERROR_STOP=1", "-q", "-f", "/bootstrap/bootstrap.sql"]


def test_nothing_else_of_pg_bootstrap_changes() -> None:
    svc = SERVICES["pg-bootstrap"]
    assert set(svc) == {"image", "depends_on", "environment", "entrypoint", "volumes", "restart"}
    assert str(svc["image"]).startswith("pgvector/pgvector:1.0.0-pg17@sha256:5b07d56d")
    assert svc["depends_on"] == {"postgres": {"condition": "service_healthy"}}
    assert svc["restart"] == "no"
    assert svc["environment"] == {
        "PGHOST": "postgres",
        "PGUSER": "postgres",
        "PGDATABASE": "postgres",
        "PGPASSWORD": "${POSTGRES_PASSWORD}",
        "ODOO_DB_PASSWORD": "${ODOO_DB_PASSWORD:?run make env}",
        "LOGISTICS_DB_PASSWORD": "${LOGISTICS_DB_PASSWORD:?run make env}",
        "MCP_DB_PASSWORD": "${MCP_DB_PASSWORD:?run make env}",
        "MCP_APP_DB_PASSWORD": "${MCP_APP_DB_PASSWORD:?run make env}",
        "APP_WORKER_DB_PASSWORD": "${APP_WORKER_DB_PASSWORD:?run make env}",
        "APP_API_DB_PASSWORD": "${APP_API_DB_PASSWORD:?run make env}",
    }


def test_the_mounted_directory_holds_no_secret_looking_file() -> None:
    root = REPO / "infra" / "postgres"
    assert {p.name for p in root.iterdir() if p.name != "__pycache__"} == {"bootstrap.sql", "init"}
    assert [p.name for p in (root / "init").iterdir()] == ["10-databases.sh"]
    bad = re.compile(
        r"secret|password|passwd|token|\.pem$|\.key$|\.crt$|\.env|id_rsa|credential", re.I
    )
    for path in root.rglob("*"):
        if path.is_file():
            assert not bad.search(path.name), f"{path} looks like a secret"


# --- pg-bootstrap is its own step: `up --wait` fails on a one-shot container that exits 0 --------
def service_names_in(line: str) -> set[str]:
    return {t for t in line.split() if t in SERVICES}


def test_the_infrastructure_up_names_exactly_six_services_and_not_pg_bootstrap() -> None:
    lines = demo_lines()
    line = lines[first(r"\bup -d\b.*\bpostgres\b", lines)]
    assert service_names_in(line) == {
        "postgres",
        "valkey",
        "minio",
        "mailpit",
        "tei-embed",
        "tei-rerank",
    }, line
    assert "--wait" in line


def test_pg_bootstrap_runs_directly_after_the_infrastructure_up() -> None:
    lines = demo_lines()
    infra = first(r"\bup -d\b.*\bpostgres\b", lines)
    bootstrap = first(r"\brun\b.*--rm\b.*\bpg-bootstrap\b", lines)
    assert bootstrap == infra + 1, "nothing between the up and the one-shot run"
    assert "$(COMPOSE)" in lines[bootstrap]
    assert not re.search(r"\bup\b", lines[bootstrap])
    assert bootstrap < first(r"\bstop\b.*\bapi\b", lines)
    assert bootstrap < first(r"scripts/demo_db\.py template\b", lines), (
        "the template needs the roles"
    )


def test_no_up_wait_line_of_the_demo_recipe_names_pg_bootstrap() -> None:
    for line in demo_lines():
        if re.search(r"\bup\b", line):
            assert "pg-bootstrap" not in line, line
