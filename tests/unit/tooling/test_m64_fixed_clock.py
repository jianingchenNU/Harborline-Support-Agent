# ruff: noqa: PT018, E501
"""M6.4: a fixed demo clock, only with replay models and the fake ERP, in api, worker and
commerce-mcp (coordinator ruling for the demo set).

Ruling (lead, quoted): "setting `fixed_now` (env HARBORLINE_FIXED_NOW, ISO-8601 UTC) honoured by
api, worker AND commerce-mcp (its own clock, the fake ERP clock incl. every datetime.now call in
packages/erp_gateway/src/erp_gateway/fake.py, approval-token validation) ONLY when
MODEL_MODE=replay and ERP_ADAPTER=fake; each of the three services refuses to start when it is
set with any other MODEL_MODE or adapter (one test per service); a static test that no production
module calls datetime.now outside the clock factory in those paths; `make demo` passes it (e.g.
2026-12-08T10:00:00Z) and nothing else does; .env.example may only carry it commented."

THE INTERFACE THESE TESTS FIX for the implementer:
- `common.clock` (new): `ENV_NAME = "HARBORLINE_FIXED_NOW"`, `FixedClockRefused(RuntimeError)` (its
  message names HARBORLINE_FIXED_NOW and never a secret), and
  `resolve_clock(fixed_now, *, model_mode, erp_adapter) -> Callable[[], datetime]`: the real UTC
  clock (`common.time.utcnow`) when `fixed_now` is None; a clock that always returns `fixed_now`
  when `model_mode == "replay"` and `erp_adapter == "fake"`; otherwise raises `FixedClockRefused`.
  commerce-mcp has no model: it passes `model_mode=None`, which skips the replay condition (the api
  and worker guards enforce it on the same `make demo` command) and keeps the adapter condition.
- `common.config.Settings.fixed_now: AwareDatetime | None` read from env HARBORLINE_FIXED_NOW (an
  empty string is unset); `commerce_mcp.settings.McpSettings.fixed_now` the same, and
  NO `model_mode` field (isolation pin: commerce-mcp has no model). `Settings` refuses to be built (a
  `ValueError`, message naming HARBORLINE_FIXED_NOW) when `fixed_now` is set and the mode is not
  replay or the adapter is not fake; `McpSettings` when the adapter is not fake.
- `api.app.create_app(settings)`, `worker.main.on_startup(ctx)` and
  `commerce_mcp.asgi.build_app(settings)` call `resolve_clock` with their settings (so each
  refuses even when the settings object was built without validation) and use the result as the
  service clock; the fake ERP gets the same clock.
- `FakeErpAdapter` takes every time from its `clock` (no `datetime.now` but the default).
- compose passes `HARBORLINE_FIXED_NOW: ${HARBORLINE_FIXED_NOW:-}` to api, worker and
  commerce-mcp, and NO `MODEL_MODE` to commerce-mcp; only `make demo` sets it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from common.errors import Unauthorized
from fakes.approval_tokens import TestSigner
from fakes.llm_api import REPO

FIXED = datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC)
FIXED_TEXT = "2026-12-08T10:00:00Z"
ENV = "HARBORLINE_FIXED_NOW"


def clock_mod() -> Any:
    import importlib

    return importlib.import_module("common.clock")


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    monkeypatch.chdir(tmp_path)  # no .env
    for name in ("HARBORLINE_FIXED_NOW", "MODEL_MODE", "ERP_ADAPTER", "CHECKPOINT_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    monkeypatch.setenv("VALKEY_URL", "redis://:secret@example.test:6390/2")
    monkeypatch.setenv("MCP_DATABASE_URL", "postgresql+asyncpg://m:p@h/db")
    from common.config import get_settings

    get_settings.cache_clear()
    return monkeypatch


def settings_with(env: pytest.MonkeyPatch, *, mode: str, adapter: str, fixed: str | None) -> Any:
    from common.config import Settings

    env.setenv("MODEL_MODE", mode)
    env.setenv("ERP_ADAPTER", adapter)
    if fixed is not None:
        env.setenv(ENV, fixed)
    return Settings()  # pyright: ignore[reportCallIssue]


# --- the clock function -----------------------------------------------------------------------------
def test_without_a_model_mode_only_the_adapter_condition_applies() -> None:
    mod = clock_mod()
    assert mod.resolve_clock(FIXED, model_mode=None, erp_adapter="fake")() == FIXED
    with pytest.raises(mod.FixedClockRefused, match=ENV):
        mod.resolve_clock(FIXED, model_mode=None, erp_adapter="odoo")
    assert mod.resolve_clock(None, model_mode=None, erp_adapter="odoo")() is not None


def test_an_unset_fixed_now_is_the_real_clock_in_every_mode() -> None:
    mod = clock_mod()
    for mode in ("unavailable", "replay", "live"):
        for adapter in ("fake", "odoo"):
            now = mod.resolve_clock(None, model_mode=mode, erp_adapter=adapter)()
            assert abs(datetime.now(UTC) - now) < timedelta(seconds=5)


def test_a_fixed_now_with_replay_and_the_fake_erp_is_a_constant_clock() -> None:
    clock = clock_mod().resolve_clock(FIXED, model_mode="replay", erp_adapter="fake")
    assert clock() == FIXED and clock() == FIXED and clock().tzinfo is not None


@pytest.mark.parametrize(
    ("mode", "adapter"),
    [("unavailable", "fake"), ("live", "fake"), ("replay", "odoo"), ("live", "odoo")],
)
def test_a_fixed_now_with_any_other_mode_or_adapter_is_refused(mode: str, adapter: str) -> None:
    mod = clock_mod()
    with pytest.raises(mod.FixedClockRefused, match=ENV) as err:
        mod.resolve_clock(FIXED, model_mode=mode, erp_adapter=adapter)
    assert isinstance(err.value, RuntimeError)


# --- settings ------------------------------------------------------------------------------------------
def test_settings_read_the_env_name_and_treat_an_empty_value_as_unset(
    env: pytest.MonkeyPatch,
) -> None:
    ok = settings_with(env, mode="replay", adapter="fake", fixed=FIXED_TEXT)
    assert ok.fixed_now == FIXED
    empty = settings_with(env, mode="live", adapter="odoo", fixed="")
    assert empty.fixed_now is None, "compose passes an empty string when it is not set"
    env.delenv(ENV, raising=False)
    assert settings_with(env, mode="live", adapter="odoo", fixed=None).fixed_now is None


@pytest.mark.parametrize(
    ("mode", "adapter"), [("unavailable", "fake"), ("live", "fake"), ("replay", "odoo")]
)
def test_settings_refuse_a_fixed_now_outside_replay_and_fake(
    env: pytest.MonkeyPatch, mode: str, adapter: str
) -> None:
    with pytest.raises(ValueError, match=ENV):
        settings_with(env, mode=mode, adapter=adapter, fixed=FIXED_TEXT)


def test_a_naive_timestamp_is_not_accepted(env: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        settings_with(env, mode="replay", adapter="fake", fixed="2026-12-08T10:00:00")


def mcp_settings(env: pytest.MonkeyPatch, *, adapter: str, fixed: str | None) -> Any:
    from commerce_mcp.settings import McpSettings

    env.delenv(ENV, raising=False)
    env.setenv("ERP_ADAPTER", adapter)
    if fixed is not None:
        env.setenv(ENV, fixed)
    return McpSettings()  # pyright: ignore[reportCallIssue]


def test_commerce_mcp_settings_honour_it_only_with_the_fake_erp_and_hold_no_model_setting(
    env: pytest.MonkeyPatch,
) -> None:
    from commerce_mcp.settings import McpSettings

    assert "model_mode" not in McpSettings.model_fields, "commerce-mcp has no model"
    assert mcp_settings(env, adapter="fake", fixed=FIXED_TEXT).fixed_now == FIXED
    assert mcp_settings(env, adapter="fake", fixed=None).fixed_now is None
    assert mcp_settings(env, adapter="odoo", fixed="").fixed_now is None
    env.setenv("MODEL_MODE", "live")  # whatever the environment holds is ignored here
    assert mcp_settings(env, adapter="fake", fixed=FIXED_TEXT).fixed_now == FIXED
    with pytest.raises(ValueError, match=ENV):
        mcp_settings(env, adapter="odoo", fixed=FIXED_TEXT)


# --- one refusal test per service ----------------------------------------------------------------------
def test_the_api_refuses_to_start(env: pytest.MonkeyPatch) -> None:
    from api.app import create_app

    good = settings_with(env, mode="replay", adapter="fake", fixed=FIXED_TEXT)
    bad = good.model_copy(update={"model_mode": "live"})  # built without validation on purpose
    with pytest.raises(RuntimeError, match=ENV):
        create_app(bad)


@pytest.mark.asyncio
async def test_the_worker_refuses_to_start_before_it_opens_anything(
    env: pytest.MonkeyPatch,
) -> None:
    from common.config import get_settings
    from worker.main import on_startup

    env.setenv("CHECKPOINT_DATABASE_URL", "postgresql://u:p@127.0.0.1:1/db")
    env.setenv("MODEL_MODE", "unavailable")
    env.setenv("ERP_ADAPTER", "fake")
    env.setenv(ENV, FIXED_TEXT)
    get_settings.cache_clear()
    ctx: dict[str, Any] = {}
    with pytest.raises((RuntimeError, ValueError), match=ENV):
        await on_startup(ctx)
    assert ctx == {}, "nothing was opened before the refusal"
    get_settings.cache_clear()


def test_commerce_mcp_refuses_to_start(env: pytest.MonkeyPatch) -> None:
    from commerce_mcp.asgi import build_app

    good = mcp_settings(env, adapter="fake", fixed=FIXED_TEXT).model_copy(
        update={"mcp_service_token": "t" * 40, "logistics_url": "http://logistics.invalid"}
    )
    bad = good.model_copy(update={"erp_adapter": "odoo"})  # built without validation on purpose
    with pytest.raises(RuntimeError, match=ENV):
        build_app(bad)


# --- tokens and the unset case --------------------------------------------------------------------------
def scope() -> Any:
    from commerce_mcp.tokens import ApprovalScope
    from common.money import Money

    return ApprovalScope(
        action_type="issue_credit_note", entity_type="claim", entity_id="CLM-1",
        amount=Money(amount_minor=9600, currency="EUR"), ticket_id="t-1",
        idempotency_key="idk-1", version="1", payload_hash="ph-1",
    )  # fmt: skip


def test_a_token_minted_under_fixed_now_validates_under_the_same_fixed_now() -> None:
    from commerce_mcp.tokens import decode_approval_token

    signer = TestSigner()
    clock = clock_mod().resolve_clock(FIXED, model_mode="replay", erp_adapter="fake")
    token = signer.mint(scope(), roles=["supervisor"], now=clock())
    grant = decode_approval_token(token, signer.keyset(), now=clock())
    assert grant.issued_at == FIXED
    with pytest.raises(Unauthorized):  # the real clock is days later: the token has expired
        decode_approval_token(token, signer.keyset(), now=datetime.now(UTC))


def test_with_fixed_now_unset_tokens_use_the_real_clock_as_before() -> None:
    from commerce_mcp.tokens import decode_approval_token

    signer = TestSigner()
    clock = clock_mod().resolve_clock(None, model_mode="live", erp_adapter="odoo")
    token = signer.mint(scope(), roles=["supervisor"], now=clock())
    grant = decode_approval_token(token, signer.keyset(), now=clock())
    assert abs(datetime.now(UTC) - grant.issued_at) < timedelta(seconds=5)


# --- static: nothing else reads the wall clock in these paths -----------------------------------------------
def src(path: str) -> str:
    return (REPO / path).read_text(encoding="utf-8")


def wall_clock_lines(text: str) -> list[tuple[int, str]]:
    pattern = re.compile(r"datetime\.now\(|\.utcnow\(|date\.today\(|time\.time\(\)")
    return [(n, line) for n, line in enumerate(text.splitlines(), 1) if pattern.search(line)]


def enclosing_def(text: str, line_no: int) -> str | None:
    for line in reversed(text.splitlines()[:line_no]):
        m = re.match(r"\s*(?:async\s+)?def\s+(\w+)", line)
        if m:
            return m.group(1)
    return None


def test_the_fake_erp_reads_time_only_from_its_clock() -> None:
    text = src("packages/erp_gateway/src/erp_gateway/fake.py")
    found = wall_clock_lines(text)
    assert [n for n, line in found if "clock or" not in line] == [], (
        "FakeErpAdapter: every time comes from self._clock; wall-clock lines: " + str(found)
    )


def test_commerce_mcp_has_one_clock_factory_and_no_other_wall_clock() -> None:
    allowed = {"deps.py": {"utc_now"}, "store.py": {"_now"}}
    root = REPO / "services" / "commerce-mcp" / "src" / "commerce_mcp"
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for n, _line in wall_clock_lines(text):
            assert enclosing_def(text, n) in allowed.get(path.name, set()), f"{path.name}:{n}"
    assert "resolve_clock" in src("services/commerce-mcp/src/commerce_mcp/asgi.py")


def test_the_store_clock_is_not_a_second_source_of_time_in_the_fixed_demo() -> None:
    """store._now must not be called by the Pg store's write paths without the injected clock:
    every call site of `_now(` is a default of a `clock` parameter."""
    text = src("services/commerce-mcp/src/commerce_mcp/store.py")
    calls = [n for n, line in enumerate(text.splitlines(), 1) if re.search(r"\b_now\(\)", line)]
    for n in calls:
        assert enclosing_def(text, n) == "_now" or "clock" in text.splitlines()[n - 1], (
            f"store.py:{n}"
        )


def test_api_and_worker_build_their_clock_with_resolve_clock() -> None:
    api = src("apps/api/src/api/app.py")
    worker = src("apps/worker/src/worker/main.py")
    assert "resolve_clock" in api and "clock = clock or utcnow" not in api
    assert "resolve_clock" in worker and "clock=utcnow" not in worker


# --- who may set it -------------------------------------------------------------------------------------------
def test_only_make_demo_sets_the_variable() -> None:
    from fakes.m64_env import makefile_recipes

    recipes = makefile_recipes()
    holders = [t for t, (_d, body) in recipes.items() if any(ENV in x for x in body)]
    assert holders == ["demo", "demo-record"], holders
    demo = "\n".join(recipes["demo"][1])
    assert re.search(rf"{ENV}=\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}:\d{{2}}:\d{{2}}Z", demo)
    makefile = src("Makefile")
    outside = [
        n for n, line in enumerate(makefile.splitlines(), 1)
        if ENV in line and not line.startswith("\t") and not line.lstrip().startswith("#")
    ]  # fmt: skip
    assert outside == [], f"Makefile lines {outside} set it outside the demo recipe"


def test_compose_passes_it_through_only_and_commerce_mcp_gets_no_model_mode() -> None:
    from fakes.compose_env import SERVICES, env_of

    for service in ("api", "worker", "commerce-mcp"):
        raw = SERVICES[service]["environment"]
        raw = dict(x.split("=", 1) for x in raw) if isinstance(raw, list) else raw
        assert str(raw[ENV]).replace(" ", "") == "${HARBORLINE_FIXED_NOW:-}", service
        assert env_of(service)[ENV] == "", f"{service}: unset on the host means empty here"
    assert "MODEL_MODE" not in SERVICES["commerce-mcp"]["environment"], "commerce-mcp has no model"
    for service, body in SERVICES.items():
        if service not in ("api", "worker", "commerce-mcp"):
            assert ENV not in str(body.get("environment", "")), service


def test_env_example_and_ci_carry_it_at_most_commented() -> None:
    for line in src(".env.example").splitlines():
        if ENV in line:
            assert line.lstrip().startswith("#"), ".env.example: only a commented line"
    workflows = REPO / ".github" / "workflows"
    for path in workflows.glob("*.yml"):
        assert ENV not in path.read_text(encoding="utf-8"), path.name


def test_no_other_production_file_mentions_the_variable() -> None:
    allowed = {
        "packages/common/src/common/clock.py",
        "packages/common/src/common/config.py",
        "services/commerce-mcp/src/commerce_mcp/settings.py",
    }
    found: set[str] = set()
    for root in ("apps", "packages", "services", "scripts", "evals", "infra"):
        for path in (REPO / root).rglob("*"):
            if path.is_file() and path.suffix in (".py", ".yml", ".yaml", ".sh", ".toml"):
                if {"__pycache__", ".venv", "node_modules"} & set(path.parts):
                    continue
                if ENV in path.read_text(encoding="utf-8", errors="ignore"):
                    found.add(str(path.relative_to(REPO)))
    public_demo = {"infra/compose.prod.yml", "apps/worker/src/worker/public_reset.py"}
    assert found - allowed == {"infra/compose.dev.yml"} | public_demo, found - allowed
