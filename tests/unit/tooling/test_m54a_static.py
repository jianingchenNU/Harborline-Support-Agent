# ruff: noqa: E501, PT018, S603, S607
"""M5.4a static checks: migration 0006 file, the `app_api` role wiring (bootstrap, compose, env),
the Postgres logging flags, and the redaction of `hlpat_` tokens in logs (T-SEC-5, T-SEC-8).

Owner decisions: mandate 2026-12-19 ("Signing key readable by the API only; worker/agent can
neither mint nor approve"); ruling 6 of 2026-12-20 (compose roles are the tested roles);
ruling 5 of 2026-12-18 ("tokens ... never logged").
"""

from __future__ import annotations

import importlib
import importlib.util
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import structlog
import yaml

from fakes import deployed

REPO = Path(__file__).resolve().parents[3]
COMPOSE: dict[str, Any] = yaml.safe_load((REPO / "infra" / "compose.dev.yml").read_text("utf-8"))
MIGRATIONS = sorted((REPO / "migrations" / "versions").glob("*_0006_*.py"))
TOKEN = "hlpat_" + "Ab3-_" * 8 + "xyz"  # 6 + 43 chars
assert re.fullmatch(r"hlpat_[A-Za-z0-9_-]{43}", TOKEN)
JWT = "eyJhbGciOiJFZERTQSJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl"


def env_of(service: str) -> dict[str, str]:
    raw = COMPOSE["services"][service].get("environment") or {}
    if isinstance(raw, list):
        raw = dict(i.split("=", 1) for i in raw)
    return {str(k): str(v) for k, v in raw.items()}


# --- migration 0006 -------------------------------------------------------------------------------
def test_migration_0006_exists_and_chains_onto_0005() -> None:
    assert len(MIGRATIONS) == 1, "one migration file migrations/versions/*_0006_*.py"
    src = MIGRATIONS[0].read_text("utf-8")
    assert 'revision: str = "0006"' in src
    assert re.search(r'down_revision[^=]*=\s*"0005"', src)
    for needle in (
        "app_api", "app_worker", "require_role", "approval_requests_insert_guard",
        "approval_requests_update_guard", "approval_tokens_ready", "security_barrier", "pat_audit",
        "ticket_takeovers", "approval_request_closures", "approval_decisions", "ALTER DEFAULT PRIVILEGES",
    ):  # fmt: skip
        assert needle in src, needle


class _NoRole:
    """A connection on which `SELECT 1 FROM pg_roles ...` finds nothing."""

    def execute(self, *_a: Any, **_k: Any) -> Any:
        class R:
            def scalar(self) -> None:
                return None

        return R()


@pytest.mark.parametrize("role", ["app_api", "app_worker"])
def test_migration_0006_refuses_when_a_role_is_missing(role: str) -> None:
    assert MIGRATIONS, "migration 0006 is missing"
    spec = importlib.util.spec_from_file_location("m0006", MIGRATIONS[0])
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with pytest.raises(RuntimeError, match=role):
        mod.require_role(_NoRole(), role)
    src = MIGRATIONS[0].read_text("utf-8")
    assert f'require_role(bind, "{role}")' in src or src.count("require_role(") >= 3


# --- app_api wiring -------------------------------------------------------------------------------
def test_compose_api_runs_as_app_api_and_the_tests_table_says_so() -> None:
    assert re.match(r"^postgresql\+asyncpg://app_api:", env_of("api")["DATABASE_URL"])
    assert deployed.DB_ROLES["api"] == {"DATABASE_URL": "app_api"}
    assert deployed.HOST_ONLY_ROLES["owner"] == {"DATABASE_URL": "app"}


def test_pg_bootstrap_creates_app_api_like_app_worker() -> None:
    sql = (REPO / "infra" / "postgres" / "bootstrap.sql").read_text("utf-8")
    assert "\\getenv app_api_pw APP_API_DB_PASSWORD" in sql
    assert "CREATE ROLE app_api" in sql
    assert "GRANT CONNECT ON DATABASE harborline TO app_api" in sql
    assert re.search(r"REVOKE CREATE ON SCHEMA public FROM app_api", sql)
    assert "APP_API_DB_PASSWORD" in env_of("pg-bootstrap")
    assert (
        "APP_API_DB_PASSWORD" in env_of("api")
        or "app_api:${APP_API_DB_PASSWORD" in env_of("api")["DATABASE_URL"]
    )


def test_env_template_and_dev_env_derive_the_app_api_dsn() -> None:
    template = (REPO / ".env.example").read_text("utf-8")
    assert re.search(r"^APP_API_DB_PASSWORD=__GENERATE__", template, re.M)
    assert re.search(r"^API_DATABASE_URL=__DERIVED__", template, re.M)
    script = (REPO / "scripts" / "dev_env.sh").read_text("utf-8")
    assert re.search(
        r"API_DATABASE_URL\) echo \"postgresql\+asyncpg://app_api:\$\(get APP_API_DB_PASSWORD\)@",
        script,
    )


def test_settings_has_api_database_url() -> None:
    from common.config import Settings

    assert "api_database_url" in Settings.model_fields


def test_the_worker_and_mcp_never_see_the_app_api_password_or_url() -> None:
    for service in ("worker", "commerce-mcp"):
        blob = repr(env_of(service))
        assert "APP_API_DB_PASSWORD" not in blob and "app_api" not in blob, service


# --- Postgres logging (T-SEC-8, researcher 2026-12-20) ----------------------------------------------
PG_FLAGS = {
    "log_error_verbosity": "terse",
    "log_min_error_statement": "panic",
    "log_parameter_max_length_on_error": "0",
    "log_parameter_max_length": "0",
    "log_statement": "none",
    "log_min_duration_statement": "-1",
}


def test_compose_postgres_pins_the_logging_flags() -> None:
    command = COMPOSE["services"]["postgres"].get("command")
    assert command, "postgres needs a command with -c flags (server level, not ALTER ROLE)"
    words = command.split() if isinstance(command, str) else [str(w) for w in command]
    pairs = {
        w.split("=", 1)[0]: w.split("=", 1)[1] for w in words if "=" in w and not w.startswith("-")
    }
    for i, w in enumerate(words[:-1]):
        if w == "-c" and "=" in words[i + 1]:
            k, v = words[i + 1].split("=", 1)
            pairs[k] = v
    for key, value in PG_FLAGS.items():
        assert pairs.get(key) == value, f"{key}={value} not pinned in compose postgres command"
    assert words[0] == "postgres" or "-c" in words


async def test_show_each_logging_setting_on_the_running_database() -> None:
    from sqlalchemy import text

    from fakes import m54a_pg as pg

    async with pg.rolled_back("owner") as c:
        for key, value in PG_FLAGS.items():
            got = (await c.execute(text(f"SHOW {key}"))).scalar()
            assert str(got).lower() == value, (
                f"SHOW {key} = {got!r}, expected {value!r} (recreate postgres)"
            )


def test_an_erroring_insert_leaves_no_token_in_the_postgres_container_log() -> None:
    """T-SEC-8: force a NOT NULL violation whose failing row contains a recognisable token and
    scan the server log of the running postgres container."""
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from fakes import m54a_pg as pg

    marker = "hlpat_" + "Zq9" * 14 + "ab"  # recognisable, 44 chars

    async def force() -> None:
        engine = pg.owner_engine()
        try:
            async with engine.connect() as c:
                exists = (
                    await c.execute(text("SELECT to_regclass('app.approval_tokens')"))
                ).scalar()
                assert exists is not None, "table app.approval_tokens is missing (migration 0006)"
                with pytest.raises(DBAPIError):
                    await c.execute(
                        text(
                            "INSERT INTO app.approval_tokens (approval_id, action_index, jti, token,"
                            " expires_at, created_at) VALUES (gen_random_uuid(), 0, gen_random_uuid(),"
                            " :t, NULL, now())"
                        ),
                        {"t": marker},
                    )
        finally:
            await engine.dispose()

    asyncio.run(force())
    out = subprocess.run(
        ["docker", "compose", "-f", str(REPO / "infra" / "compose.dev.yml"), "--env-file", str(REPO / ".env"),
         "logs", "--no-color", "--since", "2m", "postgres"],
        cwd=REPO, capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert out.returncode == 0, out.stderr
    assert marker not in out.stdout + out.stderr, "a bind value reached the postgres server log"


# --- redaction (T-SEC-5, T-SEC-7d) --------------------------------------------------------------------
def test_redact_secrets_processor_removes_pats_and_jwt_shapes_everywhere_in_the_event() -> None:
    redact_secrets = importlib.import_module("common.logging").redact_secrets

    event: dict[str, Any] = {
        "event": f"bad header Bearer {TOKEN}",
        "headers": {"authorization": f"Bearer {TOKEN}"},
        "items": [TOKEN, {"deep": f"x{JWT}y"}],
        "exception": f"Traceback ...\nValueError: {TOKEN}",
        "n": 3,
    }
    out = redact_secrets(None, "error", event)
    blob = repr(out)
    assert TOKEN not in blob and JWT not in blob
    assert "hlpat_" not in blob
    assert out["n"] == 3 and out["event"].startswith("bad header")


def test_configure_logging_redacts_after_exception_formatting_and_before_rendering(
    capsys: pytest.CaptureFixture[str],
) -> None:
    clog = importlib.import_module("common.logging")
    configure_logging, get_logger = clog.configure_logging, clog.get_logger
    redact_secrets = clog.redact_secrets

    structlog.reset_defaults()
    configure_logging("INFO")
    procs = structlog.get_config()["processors"]
    names = [getattr(p, "__name__", type(p).__name__) for p in procs]
    assert "redact_secrets" in names
    at = names.index("redact_secrets")
    formatters = [
        i
        for i, n in enumerate(names)
        if n in ("format_exc_info", "ExceptionRenderer", "ExceptionDictTransformer")
    ]
    assert formatters and max(formatters) < at, "redaction must run after the exception formatter"
    assert at < len(procs) - 1, "and before the renderer (the last processor)"
    assert redact_secrets in procs
    log = get_logger("t")
    try:
        raise ValueError(f"driver said {TOKEN}")
    except ValueError:
        log.exception("failed", detail=f"x {TOKEN}")
    log.info(f"plain {TOKEN}")
    out = capsys.readouterr().out
    assert TOKEN not in out and "hlpat_" not in out
    structlog.reset_defaults()


def test_stdlib_loggers_go_through_the_same_redaction(capsys: pytest.CaptureFixture[str]) -> None:
    import logging

    from common.logging import configure_logging

    structlog.reset_defaults()
    configure_logging("INFO")
    logging.getLogger("harborline.stdlib").error("auth failed for Bearer %s", TOKEN)
    out = capsys.readouterr()
    assert "auth failed" in out.out + out.err, "the stdlib record must reach the configured output"
    assert TOKEN not in out.out + out.err
    structlog.reset_defaults()


def test_the_repository_secret_scan_matches_pats_and_jwt_shapes_in_committed_files() -> None:
    """T-SEC-5: no committed file (cassettes and eval data included; test sources excluded,
    they build tokens at run time) holds a PAT or a JWT."""
    files = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    pat = re.compile(r"hlpat_[A-Za-z0-9_-]{43}")
    jwt = re.compile(r"eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}")
    hits: list[str] = []
    for name in files:
        if name.startswith(("tests/", "specs/", ".specify/", "docs/")) or name.endswith(
            (".lock", ".png", ".jpg", ".pdf", ".dump")
        ):
            continue
        path = REPO / name
        if not path.is_file():
            continue
        try:
            data = path.read_text("utf-8")
        except UnicodeDecodeError:
            continue
        if pat.search(data) or jwt.search(data):
            hits.append(name)
    assert not hits, hits
