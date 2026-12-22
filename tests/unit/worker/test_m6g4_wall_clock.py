# ruff: noqa: F811
"""M6 gate 4, ruling C3: the worker puts into the job context the same wall clock it gives
`GraphDeps`, so the SLA job's claim and 24-hour count use the clock `send_reply` uses."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from test_m64_worker_start import (
    FIXED,
    replay_settings,
    stub_collaborators,
    worker_env,  # noqa: F401  (pytest fixture)
)


async def test_under_the_fixed_clock_the_job_context_holds_the_real_wall_clock(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    ctx: dict[str, Any] = {}
    await wm.start(ctx, replay_settings().model_copy(update={"fixed_now": FIXED}))
    (deps,) = captured
    assert deps.wall_clock is not None
    assert ctx["wall_clock"] is deps.wall_clock
    assert ctx["clock"]() == FIXED
    assert abs(ctx["wall_clock"]() - datetime.now(UTC)) < timedelta(minutes=1)


async def test_a_wall_clock_given_to_start_reaches_the_job_context(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    wall = lambda: FIXED.replace(year=2030)  # noqa: E731
    ctx: dict[str, Any] = {}
    await wm.start(ctx, replay_settings(), clock=lambda: FIXED, wall_clock=wall)
    assert ctx["wall_clock"] is wall
    assert captured[0].wall_clock is wall


async def test_without_a_fixed_clock_the_job_context_has_no_other_wall_clock(
    worker_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import worker.main as wm

    captured = stub_collaborators(monkeypatch)
    ctx: dict[str, Any] = {}
    await wm.start(ctx, replay_settings())
    assert ctx.get("wall_clock") is captured[0].wall_clock is None
