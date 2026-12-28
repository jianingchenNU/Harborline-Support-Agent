# ruff: noqa: F811, F401
"""M10.7: what a page shows of a reply has the run clock, also when that clock stands still."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from common.db import make_session_factory
from fakes.intake_env import build_app
from fakes.m7b5_env import add_message, add_ticket
from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration
RUN_CLOCK = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


async def test_own_replies_and_their_events_have_the_run_clock(env: Env) -> None:
    env.app = build_app(
        env.settings,
        store=env.store,
        session_factory=make_session_factory(env.api, clock=lambda: RUN_CLOCK),
        enqueuer=env.enqueuer,
        clock=lambda: RUN_CLOCK,
    )
    lee = await env.user(["specialist"])
    ticket = await add_ticket(env, status="in_progress", assignee_id=str(lee.id))
    message = await add_message(env, ticket)
    written = [str(uuid.uuid4()) for _ in range(2)]
    for reply in written:
        body = {"reply_id": reply, "message_id": str(message), "reply_text": "Please wait."}
        sent = await env.call(lee, "POST", f"/v1/tickets/{ticket}/replies", body)
        assert sent.status_code == 200, sent.text

    page = (await env.call(lee, "GET", f"/v1/tickets/{ticket}")).json()
    trail = (await env.call(lee, "GET", f"/v1/tickets/{ticket}/events")).json()
    times = [d["created_at"] for d in page["drafts"]] + [e["at"] for e in trail["items"]]
    assert {datetime.fromisoformat(t).replace(microsecond=0) for t in times} == {RUN_CLOCK}
    assert datetime.fromisoformat(page["read_at"]) == RUN_CLOCK
    assert [d["id"] for d in page["drafts"]] == written  # the order stays
