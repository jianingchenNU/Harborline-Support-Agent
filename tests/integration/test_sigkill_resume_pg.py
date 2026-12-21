# ruff: noqa: PT018
"""M5.1b: a worker process killed with SIGKILL inside a model call; a new process resumes.

Owner carry-over (M5.1 note): "A worker killed mid-run resumes from the checkpoint without
repeating a completed tool call". Child process: `fakes.durable_runner` (real job, real pipeline,
`AsyncPostgresSaver`, fake model, contact lookup recorded to a file per call). The crashed
process holds its (short, 2 s) lease until it expires; the resuming process starts after that.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from fakes.durable_env import DurableEnv, dump

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
LEASE_SECONDS = 2.0


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[DurableEnv]:
    e = await DurableEnv.open(tmp_path)
    try:
        yield e
    finally:
        await e.close()


def spawn(root: Path, message_id: str, mode: str) -> Any:
    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO / "tests"), str(REPO), child_env.get("PYTHONPATH", "")]
    )
    return asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "fakes.durable_runner",
        "--root",
        str(root),
        "--message-id",
        message_id,
        "--mode",
        mode,
        "--lease-seconds",
        str(LEASE_SECONDS),
        cwd=str(REPO),
        env=child_env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


def lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


async def test_a_killed_worker_is_resumed_without_repeating_the_contact_lookup(
    env: DurableEnv, tmp_path: Path
) -> None:
    ids = await env.deliver_mail()
    message_id, ticket_id = ids["message_id"], ids["ticket_id"]

    crashed = await spawn(tmp_path, message_id, "crash")
    try:
        marker = tmp_path / "classify_started"
        for _ in range(600):  # up to 60 s for imports, connection and identify_sender
            if marker.exists() or crashed.returncode is not None:
                break
            await asyncio.sleep(0.1)
        if not marker.exists():
            out, err = await crashed.communicate()
            pytest.fail(f"the child never reached classify: {out!r} {err[-2000:]!r}")
        crashed.send_signal(signal.SIGKILL)
        await crashed.wait()
    finally:
        if crashed.returncode is None:
            crashed.kill()
            await crashed.wait()
    assert crashed.returncode == -signal.SIGKILL
    assert len(lines(tmp_path / "lookups.log")) == 1  # identify_sender's lookup ran once
    assert (await env.message(message_id)).processed_at is None

    await asyncio.sleep(LEASE_SECONDS + 0.7)  # the dead worker's lease runs out
    resumed = await spawn(tmp_path, message_id, "resume")
    out, err = await asyncio.wait_for(resumed.communicate(), 120)
    assert resumed.returncode == 0, err[-2000:]
    assert json.loads(out.decode().strip().splitlines()[-1]) == {"result": "processed"}

    assert len(lines(tmp_path / "lookups.log")) == 1  # NOT repeated by the resuming process
    assert len(lines(tmp_path / "classify_calls.log")) == 2  # killed call + the resumed one
    assert (await env.message(message_id)).processed_at is not None
    ticket = await env.ticket(ticket_id)
    # M6.3: the resumed worker is a real process on the dev settings. Its reply is either sent
    # (`resolved`, dev Mailpit up) or held for a person (`send_failed` with no SMTP host,
    # `reply_rate_limited` when the dev database's history to the shared test address already holds
    # the limit); never lost, never twice. What this test is about is the resume, not the send.
    assert (ticket.status, ticket.status_reason) in {
        ("resolved", None),
        ("human_review", "send_failed"),
        ("human_review", "reply_rate_limited"),
    }
    events = await env.events(ticket_id)
    assert Counter(e.type for e in events)["message.classified"] == 1
    keys = Counter((e.type, dump(e.payload)) for e in events)  # identify_sender's events too
    assert max(keys.values()) == 1, [k for k, n in keys.items() if n > 1]
    effects = await env.effects(message_id)
    assert len(effects) == len(set(effects))
    assert ("identify_sender", 0) in effects and ("classify", 0) in effects
    assert await env.lease_is_free(ticket_id)
