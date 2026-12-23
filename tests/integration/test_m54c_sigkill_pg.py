# ruff: noqa: F811
"""M5.4c T-RES-1: a REAL worker process is SIGKILLed at a pending approval, and again right
before its approved write; new processes finish the job and the action is applied exactly once.

Owner decisions binding this test (quoted):
- mandate (2026-12-19): "Pending approvals survive a worker restart" (features/06) and
  "exactly-once execution after resume ... no token in checkpoints or logs";
- ruling B: "fenced lease; exactly-once node effects (app.graph_node_effects)";
- ruling C: "the approval token is never in a checkpoint".

Processes: the PARENT hosts commerce-mcp over HTTP (uvicorn on a free local port, bearer service
token, the API's signing key set, the FakeErpAdapter) and the API app (in process, as `app_api`);
the CHILDREN (`fakes.m54c_runner`) are real worker jobs using the real `McpHttpToolCaller`. The
crashed child holds its short lease until it expires.

1. child A runs the inbound job and parks (checkpoint + request committed), exits cleanly;
2. the approval arrives through the API (the parent); child B runs the resume job and is KILLED
   right before it sends the write (`at_write` marker): nothing was written;
3. child C runs the resume job after the lease expired: one credit note, one `action.executed`,
   the message processed once, no token in lg_checkpoints.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import signal
import socket
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from pydantic import SecretStr

from fakes.m54c_env import World
from fakes.m54c_fixtures import signing_keys, world  # noqa: F401  (pytest fixtures)

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
LEASE_SECONDS = 2.0
QTY = 23  # 23 x EUR 50.00 = EUR 1,150.00


@pytest.fixture
async def mcp_url(world: World) -> AsyncIterator[tuple[str, str]]:
    """commerce-mcp over HTTP in this process; yields (url, service token)."""
    app_mod: Any = __import__("commerce_mcp.app", fromlist=["create_app"])
    server_mod: Any = __import__("commerce_mcp.server", fromlist=["Deps"])
    policy_mod: Any = __import__("policy")
    w = world.mcp.wenv
    deps = server_mod.Deps(
        erp=w.erp,
        logistics=w.logistics,
        store=w.store,
        keys=w.signer.keyset(),
        policies=policy_mod.default_registry(),
        clock=w.clock,
    )
    token = secrets.token_urlsafe(24)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = app_mod.create_app(
        deps, service_token=SecretStr(token), allowed_hosts=[f"127.0.0.1:{port}"]
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.1)
    assert server.started, "the commerce-mcp test server did not start"
    try:
        yield f"http://127.0.0.1:{port}{app_mod.MCP_PATH}", token
    finally:
        server.should_exit = True
        await task


def spawn(root: Path, job: str, ident: str, url: str, token: str, mode: str, address: str) -> Any:
    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO / "tests"), str(REPO), child_env.get("PYTHONPATH", "")]
    )
    child_env["MCP_SERVICE_TOKEN"] = token  # never on the command line
    return asyncio.create_subprocess_exec(
        sys.executable, "-m", "fakes.m54c_runner",
        "--root", str(root), "--job", job, "--id", ident, "--mcp-url", url,
        "--qty", str(QTY), "--mode", mode, "--lease-seconds", str(LEASE_SECONDS),
        "--address", address,
        cwd=str(REPO), env=child_env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip


async def finish(child: Any) -> dict[str, Any]:
    out, err = await asyncio.wait_for(child.communicate(), 180)
    assert child.returncode == 0, err[-3000:]
    return json.loads(out.decode().strip().splitlines()[-1])


async def test_a_killed_worker_resumes_the_pending_approval_and_the_write_happens_once(
    world: World, mcp_url: tuple[str, str], tmp_path: Path
) -> None:
    url, token = mcp_url
    ids, _ = await world.claim_mail("1150.00")
    message_id, ticket_id = ids["message_id"], ids["ticket_id"]
    root = tmp_path  # the durable environment keeps the raw mail under root/store

    assert await finish(
        await spawn(root, "inbound", message_id, url, token, "run", world.durable.address)
    ) == {"result": "parked"}
    approval_id = await world.the_request(message_id)
    assert (root / "parked").exists()
    assert (await world.durable.message(message_id)).processed_at is None
    assert world.mcp.write_calls == []

    # "all worker processes are restarted" happened: nothing of child A exists any more
    await world.approve(approval_id, "sam")
    assert world.resumes.resumes == [approval_id]

    killed = await spawn(
        root, "resume", str(approval_id), url, token, "park", world.durable.address
    )
    try:
        for _ in range(600):
            if (root / "at_write").exists() or killed.returncode is not None:
                break
            await asyncio.sleep(0.1)
        if not (root / "at_write").exists():
            out, err = await killed.communicate()
            pytest.fail(f"the child never reached the write: {out!r} {err[-3000:]!r}")
        killed.send_signal(signal.SIGKILL)
        await killed.wait()
    finally:
        if killed.returncode is None:
            killed.kill()
            await killed.wait()
    assert killed.returncode == -signal.SIGKILL
    assert await world.mcp.credit_notes() == []  # killed before the write
    assert (await world.durable.message(message_id)).processed_at is None

    await asyncio.sleep(LEASE_SECONDS + 0.7)  # the dead worker's lease runs out
    assert await finish(
        await spawn(root, "resume", str(approval_id), url, token, "run", world.durable.address)
    ) == {"result": "processed"}
    assert [c["amount"]["amount_minor"] for c in await world.mcp.credit_notes()] == [115_000]
    assert len(await world.events(ticket_id, "action.executed")) == 1
    assert len(await world.events(ticket_id, "approval.requested")) == 1
    assert (await world.durable.message(message_id)).processed_at is not None
    assert await world.durable.lease_is_free(ticket_id)
    assert await world.closures(approval_id) == [
        {"status": "consumed", "reason": "all_actions_executed"}
    ]
    effects = await world.durable.effects(message_id)
    assert len(effects) == len(set(effects))
    assert await world.scan(await world.tokens_of(approval_id)) == []
