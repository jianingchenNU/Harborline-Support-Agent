# ruff: noqa: PT018, E501, ASYNC240
"""M6.4: `worker.main.start(ctx, settings, *, models=None, clock=None)` (lead ruling: the demo
recorder runs the worker's own wiring on the host).

Interface fixed here:
- `async worker.main.start(ctx, settings, *, models=None, clock=None) -> None` does everything
  `on_startup` did after reading the settings (pool, engine, pipeline, `ctx` entries) and is what
  `on_startup` calls. `models=None` means `build_runtime_router(settings, cassette_root=
  settings.cassette_dir)`, `clock=None` means `resolve_clock(...)` (today's behaviour). An
  override replaces only that one field of the `GraphDeps` (and `ctx["clock"]` for the clock); a
  `clock` override is not subject to `resolve_clock`'s refusals (the caller owns it).
- `WorkerSettings.on_startup` stays `on_startup`, which calls `start(ctx, get_settings())` with
  no overrides. The signing-key refusal stays in `on_startup` or `start`, before anything opens.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from common.config import Settings, get_settings

pytestmark = pytest.mark.asyncio

FIXED = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


@pytest.fixture
def worker_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith(("APPROVAL_", "CHECKPOINT_", "HARBORLINE_", "MODEL_", "ERP_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VALKEY_URL", "redis://:secret@example.test:6390/2")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@h/db")
    monkeypatch.setenv("CHECKPOINT_DATABASE_URL", "postgresql://u:p@127.0.0.1:1/db")
    cassettes = tmp_path / "cassettes"  # the replay start-up guard needs the directory to exist
    cassettes.mkdir()
    monkeypatch.setenv("CASSETTE_DIR", str(cassettes))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class FakePool:
    def __init__(self, *a: Any, **kw: Any) -> None:
        self.opened = False

    async def open(self) -> None:
        self.opened = True


class Sentinel:
    """The same object whenever the production code builds this collaborator."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return f"<{self.name}>"


def stub_collaborators(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Replace everything `start` builds that would touch a network or a database, by one shared
    object each; return the list that collects the GraphDeps handed to `build_pipeline`."""
    import psycopg_pool
    from langgraph.checkpoint.postgres import aio

    import worker.main as wm

    captured: list[Any] = []
    shared = {n: Sentinel(n) for n in ("engine", "sessions", "mcp", "schemas", "outbound", "store")}
    shared["calendar"] = Sentinel("calendar")
    shared["contacts"] = Sentinel("contacts")

    async def schemas_get() -> None:
        return None

    class Schemas:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def get(self) -> None:
            return None

    schemas = Schemas()
    monkeypatch.setattr(psycopg_pool, "AsyncConnectionPool", FakePool)
    monkeypatch.setattr(aio, "AsyncPostgresSaver", lambda pool: Sentinel("saver"))
    monkeypatch.setattr(wm, "create_engine", lambda *a, **kw: shared["engine"])
    monkeypatch.setattr(wm, "make_session_factory", lambda *a, **kw: shared["sessions"])
    monkeypatch.setattr(wm, "McpHttpToolCaller", lambda *a, **kw: shared["mcp"])
    monkeypatch.setattr(wm, "ToolSchemas", lambda *a, **kw: schemas)
    monkeypatch.setattr(wm, "build_outbound", lambda *a, **kw: shared["outbound"])
    monkeypatch.setattr(wm, "McpContactLookup", lambda *a, **kw: shared["contacts"])
    monkeypatch.setattr(wm, "calendar_from_settings", lambda *a, **kw: shared["calendar"])
    monkeypatch.setattr(
        wm.S3ObjectStore, "from_settings", classmethod(lambda cls, s: shared["store"])
    )

    def build_pipeline(deps: Any, *, checkpointer: Any) -> Any:
        captured.append(deps)
        return Sentinel("pipeline")

    monkeypatch.setattr(wm, "build_pipeline", build_pipeline)
    return captured


def replay_settings() -> Settings:
    return get_settings().model_copy(update={"model_mode": "replay", "erp_adapter": "fake"})


async def test_on_startup_calls_start_with_the_settings_and_no_override(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    calls: list[tuple[Any, ...]] = []

    async def spy(ctx: dict[str, Any], settings: Settings, **kw: Any) -> None:
        calls.append((ctx, settings, kw))

    monkeypatch.setattr(wm, "start", spy)
    ctx: dict[str, Any] = {}
    await wm.on_startup(ctx)
    assert len(calls) == 1
    got_ctx, got_settings, kw = calls[0]
    assert got_ctx is ctx
    assert got_settings == get_settings()
    assert kw.get("models") is None and kw.get("clock") is None, "today's defaults"


async def test_worker_settings_still_register_on_startup() -> None:
    import worker.main as wm

    assert vars(wm.WorkerSettings)["on_startup"] is wm.on_startup


async def test_start_with_overrides_differs_from_the_default_only_in_models_and_clock(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    settings = replay_settings()
    ctx_default: dict[str, Any] = {}
    await wm.start(ctx_default, settings)
    models = Sentinel("recording-router")
    clock = lambda: FIXED  # noqa: E731
    ctx_over: dict[str, Any] = {}
    await wm.start(ctx_over, settings, models=models, clock=clock)
    default, over = captured
    assert over.models is models and over.clock is clock
    assert default.models is not models and default.clock is not clock
    assert ctx_over["clock"] is clock, "the jobs' clock is the override too"
    for f in dataclasses.fields(default):
        if f.name in {"models", "clock"}:
            continue
        assert getattr(default, f.name) == getattr(over, f.name), f"{f.name} differs"
    assert {f.name for f in dataclasses.fields(default)} >= {"models", "clock", "outbound"}


async def test_each_override_alone_changes_only_its_own_field(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    settings = replay_settings()
    models = Sentinel("m")
    await wm.start({}, settings)
    await wm.start({}, settings, models=models)
    await wm.start({}, settings, clock=lambda: FIXED)
    base, only_models, only_clock = captured
    assert only_models.models is models and only_models.clock is base.clock
    assert only_clock.clock() == FIXED and only_clock.models is not models


async def test_a_clock_override_is_not_refused_without_replay_models(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host recorder runs with the real model mode and no HARBORLINE_FIXED_NOW: the caller's
    clock is its own (the refusals of `resolve_clock` guard the environment variable only)."""
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    settings = get_settings().model_copy(update={"model_mode": "live", "erp_adapter": "fake"})
    await wm.start({}, settings, models=Sentinel("m"), clock=lambda: FIXED)
    assert captured[0].clock() == FIXED


async def test_the_defaults_are_unchanged_when_no_override_is_given(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    seen: list[Any] = []
    real = wm.build_runtime_router

    def spy(settings: Settings, **kw: Any) -> Any:
        seen.append((settings, kw))
        return real(settings, **kw)

    monkeypatch.setattr(wm, "build_runtime_router", spy)
    settings = replay_settings()
    await wm.start({}, settings)
    assert seen and seen[0][0] is settings and seen[0][1]["cassette_root"] == settings.cassette_dir
    assert captured[0].models is not None

    seen.clear()
    await wm.start({}, settings, models=Sentinel("m"))
    assert seen == [], "an override builds no default router"


# --- the wall clock (owner ruling, first live demo run) ---------------------------------------------
# `GraphDeps.wall_clock`: None = the run clock. Under HARBORLINE_FIXED_NOW the worker gives the
# REAL UTC clock (database expiry and the reply rate window are judged in real time); the host
# recorder passes the demo clock and so passes `wall_clock=` itself.
async def test_graph_deps_has_an_optional_wall_clock_that_defaults_to_none() -> None:
    from agent.deps import GraphDeps

    field = {f.name: f for f in dataclasses.fields(GraphDeps)}.get("wall_clock")
    assert field is not None
    assert field.default is None


async def test_under_the_fixed_clock_the_worker_wires_the_real_clock_as_the_wall_clock(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    settings = replay_settings().model_copy(update={"fixed_now": FIXED})
    assert settings.fixed_now == FIXED
    ctx: dict[str, Any] = {}
    await wm.start(ctx, settings)
    (deps,) = captured
    assert deps.clock() == FIXED, "the run clock is the fixed one"
    assert deps.wall_clock is not None
    assert abs((deps.wall_clock() - datetime.now(UTC)).total_seconds()) < 60
    assert deps.wall_clock().tzinfo is not None


async def test_without_the_fixed_clock_the_worker_wires_no_wall_clock(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    await wm.start({}, replay_settings())
    assert captured[0].wall_clock is None


async def test_a_wall_clock_given_to_start_is_the_one_in_the_deps(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host recorder: the run clock is its override (the demo clock) and it passes the real
    clock as the wall clock."""
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    wall = lambda: FIXED.replace(year=2030)  # noqa: E731
    await wm.start(
        {}, replay_settings(), models=Sentinel("m"), clock=lambda: FIXED, wall_clock=wall
    )
    assert captured[0].wall_clock is wall and captured[0].clock() == FIXED


async def test_the_host_recorder_passes_a_wall_clock_to_the_worker_start() -> None:
    import ast

    path = Path(__file__).resolve().parents[3] / "evals" / "demo" / "record.py"
    calls = [
        n
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(n, ast.Call)
        and getattr(n.func, "attr", "") == "start"
        and "clock" in {k.arg for k in n.keywords}
    ]
    assert calls, "record.py starts the worker with the demo clock"
    for call in calls:
        assert "wall_clock" in {k.arg for k in call.keywords}
