# ruff: noqa: PT018
"""M5.2 part 2a, durable run (committed rows of the dev Postgres): the contact-lookup retries hold
no lock and write nothing twice.

M5.1 note (M3 gate round 1): "do not hold row locks across model or tool calls". Changelog
v1.1.15: the contact-lookup retry (3 retries, 1, 2, 4 s) keeps "exactly-once and no lock across
the lookup (M5.1b)": while `identify_sender` waits between attempts (the injected
`GraphDeps.sleep`) and while each attempt is in flight, no message or ticket row is locked and no
session of the worker role is idle in a transaction; the node's effect is written once.

Interface: `GraphDeps.sleep` (see test_contact_lookup_retry.py).
"""

from __future__ import annotations

import importlib
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from fakes.durable_env import DurableEnv, classify_hook_model
from fakes.m52_env import FlakyContacts

pytestmark = pytest.mark.integration


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[DurableEnv]:
    e = await DurableEnv.open(tmp_path)
    try:
        yield e
    finally:
        await e.close()


def job() -> Any:
    return importlib.import_module("worker.main").process_inbound_message


async def test_retries_and_waits_hold_no_lock_and_the_effect_is_written_once(
    env: DurableEnv,
) -> None:
    ids = await env.deliver_mail()
    seen: list[tuple[str, Any]] = []
    delays: list[float] = []

    async def probe(kind: str) -> None:
        seen.append((kind, await env.probe_locks(ids["ticket_id"], ids["message_id"])))

    async def at_lookup() -> None:
        await probe("lookup")

    async def sleep(seconds: float) -> None:
        delays.append(seconds)
        await probe("sleep")

    contacts = FlakyContacts(2, hook=at_lookup)
    deps = env.deps(fast=classify_hook_model(), contacts=contacts, sleep=sleep)
    pipeline = importlib.import_module("agent.pipeline").build_pipeline(
        deps, checkpointer=InMemorySaver()
    )
    ctx = env.job_ctx(pipeline, holder="W")
    assert await job()(ctx, ids["message_id"]) == "processed"

    assert delays == [1.0, 2.0]
    assert [kind for kind, _ in seen] == ["lookup", "sleep", "lookup", "sleep", "lookup"]
    for kind, probe_result in seen:
        assert probe_result.message_row_locked is False, f"message row locked during {kind}"
        assert probe_result.ticket_row_locked is False, f"ticket row locked during {kind}"
        assert probe_result.idle_in_transaction == 0, f"idle in transaction during {kind}"
    assert len(contacts.calls) == 3
    # written once: one identification, one effect row of the node, the run went on normally
    assert len(await env.events(ids["ticket_id"], "sender.identified")) == 1
    assert len(await env.events(ids["ticket_id"], "ticket.lookup_unavailable")) == 0
    effects = Counter(await env.effects(ids["message_id"]))
    assert effects[("identify_sender", 0)] == 1
    assert (await env.message(ids["message_id"])).processed_at is not None


async def test_an_outage_that_outlasts_the_retries_is_written_once_and_flags_once(
    env: DurableEnv,
) -> None:
    ids = await env.deliver_mail()
    delays: list[float] = []

    async def sleep(seconds: float) -> None:
        delays.append(seconds)
        probe = await env.probe_locks(ids["ticket_id"], ids["message_id"])
        assert probe.message_row_locked is False and probe.ticket_row_locked is False

    contacts = FlakyContacts()
    deps = env.deps(fast=classify_hook_model(), contacts=contacts, sleep=sleep)
    pipeline = importlib.import_module("agent.pipeline").build_pipeline(
        deps, checkpointer=InMemorySaver()
    )
    assert await job()(env.job_ctx(pipeline, holder="W"), ids["message_id"]) == "processed"
    assert delays == [1.0, 2.0, 4.0] and len(contacts.calls) == 4
    events = await env.events(ids["ticket_id"], "ticket.lookup_unavailable")
    assert [e.payload for e in events] == [{"message_id": ids["message_id"]}]
    assert len(await env.events(ids["ticket_id"], "sender.identified")) == 1
    assert (await env.ticket(ids["ticket_id"])).flags == ["lookup_unavailable"]
