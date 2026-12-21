# ruff: noqa: PT018
"""M5.2 part 1, durability of the SOP subgraph on committed rows of the dev Postgres
(`fakes/durable_env`, role `app_worker`).

Quoted: M5.1b "a completed tool call is its own superstep (never repeated after a crash)";
carry-over "A worker killed mid-run resumes from the checkpoint without repeating a completed
tool call (idempotency keys are derived deterministically from ticket and action)"; M5.1 note
"No row lock is held across a model or tool call".

The crash is in-process (`CheckpointPutFails`, below): armed inside tool call N of 3 (N = 1, 2, 3),
the first awaited checkpoint write after it fails, so the effect of call 2 is committed and
its checkpoint is not. The re-run must find that effect and send nothing again.
A SIGKILL variant (`fakes/durable_runner.py`) is not written: the runner child process would
need the SOP model, MCP and schema fakes of `fakes/sop_env.py` (reported to the owner).
"""

from __future__ import annotations

import importlib
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from common.time import utcnow
from fakes.durable_env import DurableEnv, SimulatedCrash, dump
from fakes.sop_env import (
    FINISH,
    PO,
    SO,
    RecordingMcp,
    SopScriptModel,
    call,
    classification_for,
    make_sop_deps,
)

pytestmark = pytest.mark.integration

THREE_CALLS = [
    call("get_order", ref=PO),
    call("get_shipment_tracking", so_no=SO),
    call("list_orders"),
    FINISH,
]


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[DurableEnv]:
    e = await DurableEnv.open(tmp_path)
    try:
        yield e
    finally:
        await e.close()


def build_pipeline(deps: Any, saver: Any) -> Any:
    return importlib.import_module("agent.pipeline").build_pipeline(deps, checkpointer=saver)


async def prepared(
    env: DurableEnv, tmp_path: Path, saver: Any
) -> tuple[dict[str, Any], SopScriptModel, RecordingMcp, Any, Any]:
    ids = await env.deliver_mail()
    mcp = RecordingMcp(tmp_path)
    model = SopScriptModel(
        responses=[], classification=classification_for("order_status"), script=list(THREE_CALLS)
    )
    deps = make_sop_deps(
        env,  # type: ignore[arg-type]  # only .store/.factory/.now are read, DurableEnv has the first two
        model=model,
        mcp_call_tool=mcp,
        schemas=await mcp.tool_schemas(),
        factory=env.factory,
        store=env.store,
        clock=utcnow,
    )
    lease_mod = importlib.import_module("agent.runs.lease")
    lease = await lease_mod.acquire(
        env.factory,
        ticket_id=UUID(ids["ticket_id"]),
        message_id=UUID(ids["message_id"]),
        holder="W",
        now=utcnow(),
    )
    assert lease is not None
    return ids, model, mcp, build_pipeline(deps, saver), lease


class CheckpointPutFails(InMemorySaver):
    """Fails ONCE on the first AWAITED checkpoint write (`aput`, the superstep's checkpoint) after
    `arm()`. The pending writes of a task (`aput_writes`) are saved in the background in
    LangGraph 1.3.x and their failure only surfaces at the end of the run, so only `aput` stops
    the run at the superstep that holds the tool call: the call's effect is committed, its
    checkpoint is not."""

    armed = False

    def arm(self) -> None:
        self.armed = True

    async def aput(self, *args: Any, **kwargs: Any) -> Any:
        if self.armed:
            self.armed = False
            raise SimulatedCrash("process died between the tool call's commit and its checkpoint")
        return await super().aput(*args, **kwargs)


@pytest.mark.parametrize("crash_after", [1, 2, 3])
async def test_a_completed_tool_call_is_not_repeated_after_a_crash(
    env: DurableEnv, tmp_path: Path, crash_after: int
) -> None:
    saver = CheckpointPutFails()
    ids, model, mcp, pipeline, lease = await prepared(env, tmp_path, saver)

    async def crash_inside_the_call(index: int) -> None:
        if index == crash_after - 1:
            saver.arm()  # the next checkpoint write is the one of this call's superstep

    mcp.on_call = crash_inside_the_call
    sent = ["get_order", "get_shipment_tracking", "list_orders"]
    with pytest.raises(SimulatedCrash):
        await pipeline(UUID(ids["message_id"]), lease)
    assert mcp.names == sent[:crash_after]  # the call was sent and its effect committed

    result = await pipeline(UUID(ids["message_id"]), lease)  # the re-run
    assert mcp.names == sent  # no completed call was sent again
    assert mcp.write_calls == []
    assert result.review_reason is None
    (sop_result,) = result.state["sop_results"]
    assert [c["name"] for c in sop_result["calls"]] == sent
    assert len(model.gather_calls) == 4  # 3 proposals + finish: no model turn is asked twice
    effects = await env.effects(ids["message_id"])
    assert len(effects) == len(set(effects))
    assert [n for n, _ in effects].count("sop_call_tool") == 3
    assert [n for n, _ in effects].count("sop_start") == 1
    started = await env.events(ids["ticket_id"], "sop.started")
    assert len(started) == 1
    keys = Counter((e.type, dump(e.payload)) for e in await env.events(ids["ticket_id"]))
    assert max(keys.values()) == 1, [k for k, n in keys.items() if n > 1]
    assert (await env.ticket(ids["ticket_id"])).status == "resolved"  # M6.3: the reply was sent


async def test_a_completed_run_replayed_from_its_checkpoint_calls_nothing(
    env: DurableEnv, tmp_path: Path
) -> None:
    ids, model, mcp, pipeline, lease = await prepared(env, tmp_path, InMemorySaver())
    await pipeline(UUID(ids["message_id"]), lease)
    sent, turns = list(mcp.names), len(model.gather_calls)
    await pipeline(
        UUID(ids["message_id"]), lease
    )  # the run is pending until the job sets processed_at: resumed
    # the recorded effects answer every node; no tool and no model turn is repeated
    assert mcp.names == sent
    assert len(model.gather_calls) == turns


async def test_no_row_lock_or_open_transaction_while_the_model_or_a_tool_is_called(
    env: DurableEnv, tmp_path: Path
) -> None:
    ids, model, mcp, pipeline, lease = await prepared(env, tmp_path, InMemorySaver())
    seen: list[tuple[str, Any]] = []

    async def at_tool(index: int) -> None:
        seen.append(("tool", await env.probe_locks(ids["ticket_id"], ids["message_id"])))

    async def at_turn(index: int) -> None:
        seen.append(("gather", await env.probe_locks(ids["ticket_id"], ids["message_id"])))

    mcp.on_call = at_tool
    model.hook = at_turn
    await pipeline(UUID(ids["message_id"]), lease)
    kinds = [k for k, _ in seen]
    assert kinds.count("tool") == 3 and kinds.count("gather") == 4  # every call was probed
    for kind, probe in seen:
        assert probe.message_row_locked is False, f"message row locked during a {kind} call"
        assert probe.ticket_row_locked is False, f"ticket row locked during a {kind} call"
        assert probe.idle_in_transaction == 0, f"idle in transaction during a {kind} call"
