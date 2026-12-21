# ruff: noqa: PT018
"""M5.2 part 2a, worker liveness: missing tool schemas are re-read by a later job.

Orchestrator decision (changelog v1.1.16 follow-up): "the worker reads the commerce-mcp tool
schemas at start-up; when they are missing then (commerce-mcp down at that moment) a later job
re-reads them before its run instead of every SOP ending `erp_unavailable` until restart; still
`erp_unavailable` if commerce-mcp is down at job time." Owner carry-over (changelog v1.1.15):
"ERP unavailable routes to humans and never half-writes" (`12_erp_integration`).

Interface fixed for the implementer:
- `agent.tools.schemas.ToolSchemas` (see tests/unit/agent/test_tool_schemas.py);
- `agent.deps.GraphDeps.tool_schemas: ToolSchemas | None = None`: when set, it is the source of
  the run's tool schemas (`await tool_schemas.get()`), and the static `mcp_tool_schemas` is
  only the fallback when it is None;
- the pipeline asks it ONCE per run, before the first node that needs the schemas: a run with
  missing schemas costs one fetch attempt, not one per node; a run whose schemas are known costs
  none.
"""

from __future__ import annotations

import ast
import importlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from fakes.intake_env import IntakeEnv
from fakes.m52_env import run_mail
from fakes.m61_env import KeywordReranker, ingest_kb, kb_deps
from fakes.sop_env import RecordingMcp

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]


class Fetcher:
    """What the worker's `ToolSchemas` fetches: commerce-mcp's schemas once it is `up`."""

    def __init__(self, schemas: Mapping[str, Any]) -> None:
        self.schemas = schemas
        self.up = False
        self.raises: Exception | None = None
        self.calls = 0

    async def __call__(self) -> Mapping[str, Any] | None:
        self.calls += 1
        if self.raises is not None:
            raise self.raises
        return self.schemas if self.up else None


@pytest.fixture
def mcp(tmp_path: Any) -> RecordingMcp:
    return RecordingMcp(tmp_path)


async def fixture_fetcher(mcp: RecordingMcp) -> tuple[Fetcher, Any]:
    fetcher = Fetcher(await mcp.tool_schemas())
    holder = importlib.import_module("agent.tools.schemas").ToolSchemas(fetcher)
    return fetcher, holder


async def go(intake: IntakeEnv, mcp: RecordingMcp, holder: Any, mid: str) -> Any:
    return await run_mail(intake, mcp, mid=mid, tool_schemas=holder, use_static_schemas=False)


async def test_a_later_job_reads_the_missing_schemas_and_its_sop_runs(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    fetcher, holder = await fixture_fetcher(mcp)

    down = await go(intake, mcp, holder, "ts-1")  # commerce-mcp was down at start-up and now
    assert down.result.review_reason == "erp_unavailable"
    assert (down.ticket.status, down.ticket.status_reason) == ("human_review", "erp_unavailable")
    assert mcp.calls == [] and fetcher.calls == 1  # one attempt for the whole run

    fetcher.up = True  # commerce-mcp is back; the worker was NOT restarted
    ok = await go(intake, mcp, holder, "ts-2")
    assert ok.result.review_reason is None
    assert mcp.names == ["get_order"]
    assert (ok.ticket.status, ok.ticket.status_reason) == ("resolved", None)
    assert fetcher.calls == 2

    again = await go(intake, mcp, holder, "ts-3")  # known now: nothing is fetched again
    assert again.result.review_reason is None
    assert fetcher.calls == 2


async def test_still_unavailable_when_commerce_mcp_is_down_at_job_time(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    fetcher, holder = await fixture_fetcher(mcp)
    for n in range(3):
        run = await go(intake, mcp, holder, f"ts-down-{n}")
        assert run.result.review_reason == "erp_unavailable"
        assert (await intake.message(run.ids["message_id"])).processed_at is not None
    assert fetcher.calls == 3 and mcp.calls == []  # each job tried once, nothing was sent


async def test_a_fetch_that_raises_is_erp_unavailable_not_a_failed_job(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    fetcher, holder = await fixture_fetcher(mcp)
    fetcher.raises = RuntimeError("connection refused")
    run = await go(intake, mcp, holder, "ts-raise")
    assert run.result.review_reason == "erp_unavailable"
    assert (await intake.message(run.ids["message_id"])).processed_at is not None


async def test_schemas_known_at_start_up_are_never_fetched_again(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    fetcher, holder = await fixture_fetcher(mcp)
    fetcher.up = True
    assert await holder.get() is not None  # the worker's start-up read
    assert fetcher.calls == 1
    run = await go(intake, mcp, holder, "ts-known")
    assert run.result.review_reason is None and fetcher.calls == 1


async def test_an_sop_that_needs_no_tool_does_not_depend_on_the_schemas(
    intake: IntakeEnv, mcp: RecordingMcp
) -> None:
    _, holder = await fixture_fetcher(mcp)  # never up
    await ingest_kb(intake)
    run = await run_mail(
        intake,
        mcp,
        mid="ts-gen",
        intent="other",
        script=[],
        tool_schemas=holder,
        use_static_schemas=False,
        deps_extra=kb_deps(KeywordReranker("")),  # M6.1: SOP-GEN-01 answers from the KB
    )
    assert run.result.review_reason is None
    # M6.3: intent `other` is L0, so its draft is held for review
    assert (run.ticket.status, run.ticket.status_reason) == ("human_review", "autonomy_review")


# --- the worker wires it ---------------------------------------------------------------------
def test_the_worker_hands_the_graph_a_tool_schemas_provider() -> None:
    """Static: `worker.main` builds `GraphDeps(..., tool_schemas=ToolSchemas(...))`."""
    source = (REPO / "apps" / "worker" / "src" / "worker" / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    deps_calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "GraphDeps"
    ]
    assert len(deps_calls) == 1
    assert "tool_schemas" in {kw.arg for kw in deps_calls[0].keywords}
    assert "ToolSchemas" in source
