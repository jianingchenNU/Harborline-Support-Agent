"""M5.2a follow-up (containers): a cassette miss in the worker is `model_unavailable`.

Owner ruling 2026-12-19: "a cassette miss is handled as model_unavailable (human_review), never
an error loop and never a live call". The worker runs its real pipeline on the dev Postgres
(like tests/unit/agent/test_classify_node.py) with the router `build_runtime_router` builds from
the worker's replay settings; the e-mail was never recorded, so the model call is a miss.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from agent.llm.router import build_runtime_router
from common.config import Settings
from fakes import deployed
from fakes.compose_env import REPO
from fakes.eml import build_eml
from fakes.intake_env import IntakeEnv

pytestmark = pytest.mark.integration

OUTAGE_PATH = [
    "normalize",
    "guard_input",
    "identify_sender",
    "classify",
    "human_review",
    "update_ticket",
]


@pytest.fixture
async def intake() -> AsyncIterator[IntakeEnv]:
    env = await IntakeEnv.open()
    try:
        yield env
    finally:
        await env.close()


def replay_settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url="postgresql+asyncpg://u:p@localhost/db",  # pyright: ignore[reportArgumentType]
        valkey_url="redis://localhost:6379/1",  # pyright: ignore[reportArgumentType]
        **deployed.settings_values("worker"),  # what the worker is deployed with (R6)
        cassette_dir=REPO / "evals" / "cassettes",
        anthropic_api_key="sk-ant-test-not-a-real-key",  # pyright: ignore[reportArgumentType]
    )


async def test_a_cassette_miss_sends_the_ticket_to_a_human_once_and_sends_nothing(
    intake: IntakeEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = build_eml(
        message_id="<miss-1@nordhavn.example>",
        body="Hello,\n\nWhere is our order with PO NH-4471? zebra-never-recorded-4471\n",
    )
    r = await intake.deliver(raw)
    assert r.status_code == 200, r.text
    ids: dict[str, Any] = r.json()

    sent: list[str] = []

    def boom(*_a: Any, **_k: Any) -> Any:
        sent.append("request")
        raise AssertionError("a request left the process")

    import httpx

    import agent.llm.live as live_mod

    monkeypatch.setattr(httpx.AsyncClient, "send", boom)
    monkeypatch.setattr(httpx.Client, "send", boom)
    monkeypatch.setattr(live_mod, "build_live_model", boom)

    router = build_runtime_router(replay_settings(), cassette_root=replay_settings().cassette_dir)
    # `process` asserts the worker job returned "processed": a miss is not a raised error
    result = await intake.process(ids["message_id"], router=router)

    ticket = await intake.ticket(ids["ticket_id"])
    assert (ticket.status, ticket.status_reason) == ("human_review", "model_unavailable")
    assert result.review_reason == "model_unavailable"
    assert result.path == OUTAGE_PATH
    assert result.classification is None
    assert len(router.get("fast").misses) == 1  # type: ignore[attr-defined]  # no retry loop
    assert sent == []
    # processed once: a redelivery finds nothing to do
    assert await intake.run_worker(ids["message_id"]) == "already_processed"
