# ruff: noqa: F401, F811
"""M7.B7 on the worker's own throwaway database: the demo accounts, their access tokens, and the
example request that needs two keys, decided through the real API and handed to the real resume job
and sweeper (nothing may be carried out, sent or tried again)."""

from __future__ import annotations

import asyncio
import os
import random
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.pipeline import build_pipeline
from evals.demo import console
from fakes import m54a_pg as pg
from fakes.durable_env import make_deps
from fakes.fake_chat_model import FakeChatModel
from fakes.m54b_env import Env, SigningKeys
from fakes.m54b_fixtures import env, signing_keys
from fakes.m57_env import SweepRedis
from fakes.m64_demo_db import demo_db
from worker.main import resume_approval
from worker.sweeper import sweep

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 8, 10, tzinfo=UTC)
ADDRESS = "http://localhost:3000"


async def example(env: Env) -> tuple[Any, dict[str, Any]]:
    """(request id, its row); a ticket number of its own, as this database is not made anew."""
    number = random.randint(1, 90_000)  # noqa: S311
    approval_id = await console.create_example(env.owner, NOW, ticket_no=number)
    return approval_id, await env.row(approval_id)


async def one(env: Env, sql: str, **params: Any) -> Any:
    async with env.owner.connect() as c:
        return (await c.execute(text(sql), params)).scalar_one()


async def test_the_accounts_have_no_token_until_the_file_is_written(
    env: Env, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    m = demo_db()
    await asyncio.to_thread(m.create_accounts, dict(os.environ))
    count = (
        "SELECT count(*) FROM app.personal_access_tokens p JOIN app.users u ON u.id = p.user_id"
        " WHERE u.email LIKE 'demo-%@harborline.example'"
    )
    assert await one(env, count) == 0
    path = tmp_path / "access.txt"
    await console.write_access_file(env.owner, path, ADDRESS)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    content = path.read_text()
    assert ADDRESS in content
    tokens = [x for x in content.splitlines() if x.startswith("hlpat_")]
    who = [(await env.call(t, "GET", "/v1/auth/me")).json() for t in tokens]
    assert [(w["name"], w["roles"]) for w in who] == [
        ("Sam", ["supervisor"]),
        ("Fei", ["finance"]),
        ("Lee", ["specialist"]),
        ("Cora", ["compliance"]),
    ]
    assert await one(env, count) == 4, "none for the account of make demo"
    limit = datetime.now(UTC) + timedelta(days=1)
    assert await one(env, count + " AND p.expires_at <= :limit", limit=limit) == 4
    printed = capfd.readouterr()
    assert "hlpat_" not in printed.out + printed.err


async def test_the_example_is_labelled_and_needs_a_supervisor_and_finance(env: Env) -> None:
    approval_id, row = await example(env)
    assert sorted(row["approvers_required"]) == ["finance", "supervisor"]
    assert row["tier"] == "R3"
    assert "REF-TWO-KEY" in row["verdicts"][0]["rule_ids"]
    ticket = await env.ticket_row(row["ticket_id"])
    assert ticket["flags"] == ["example"]
    assert ticket["status"] == "awaiting_approval"
    sam = await env.user(["supervisor"])
    detail = await env.call(sam, "GET", f"/v1/approvals/{approval_id}")
    assert detail.json()["ticket_flags"] == ["example"]
    page = await env.call(sam, "GET", f"/v1/tickets/{row['ticket_id']}")
    assert page.status_code == 200
    assert "example" in page.json()["messages"][0]["body_text"]


@pytest.mark.parametrize("ending", ["approve", "reject", "takeover"])
async def test_a_decision_on_the_example_leads_to_nothing(env: Env, ending: str) -> None:
    approval_id, row = await example(env)
    sam, fei = await env.user(["supervisor"]), await env.user(["finance"])
    if ending == "approve":
        first = await env.decide(sam, approval_id)
        assert first.json()["keys_missing"] == ["finance"]
        again = await env.decide(sam, approval_id)
        assert again.json()["error"] == "distinct_approvers_required"
        last = await env.decide(fei, approval_id)
        assert last.json()["status"] == "approved"
    else:
        assert (await env.decide(sam, approval_id, ending)).status_code == 200
    assert env.enqueuer.resumes == [approval_id]
    before = await env.events(row["ticket_id"])

    worker = pg.worker_engine()
    try:
        factory = async_sessionmaker(worker, expire_on_commit=False)
        deps = make_deps(
            store=None, session_factory=factory, fast=FakeChatModel(responses=[]), contacts=None
        )
        pipeline = build_pipeline(deps, checkpointer=InMemorySaver())
        ctx: dict[str, Any] = {"session_factory": factory, "pipeline": pipeline}
        for _ in range(2):  # the job of the API, and one more
            assert await resume_approval(ctx, str(approval_id)) == "already_resumed"
        redis = SweepRedis()
        later = datetime.now(UTC) + timedelta(days=1)
        await sweep(
            {"session_factory": factory, "redis": redis, "clock": lambda: later,
             "sweeper_enabled": True}
        )  # fmt: skip
    finally:
        await worker.dispose()
    assert not [e for e in redis.enqueued if e[1][0] in (str(approval_id), str(row["message_id"]))]
    assert await env.events(row["ticket_id"]) == before, "no execution, no error, no flag"
    mails = "SELECT count(*) FROM app.outbound_messages WHERE ticket_id = :t"
    assert await one(env, mails, t=row["ticket_id"]) == 0


async def test_the_reader_sees_the_decision_and_the_end_of_the_held_reply(env: Env) -> None:
    approval_id, row = await example(env)
    reader = console.Reader(env.owner.url.render_as_string(hide_password=False))
    message = str(row["message_id"])
    status, number = await asyncio.to_thread(reader.approval, str(approval_id))
    assert status == "awaiting_approval"
    assert number == (await env.ticket_row(row["ticket_id"]))["ticket_no"]
    assert await asyncio.to_thread(reader.reply_end, message) is None
    for type_, seen in (("reply.released", None), ("reply.sent", "reply.sent")):
        await env.owner_sql(
            "INSERT INTO app.ticket_events (ticket_id, type, actor) VALUES (:t, :y, 'system')",
            t=row["ticket_id"], y=type_,
        )  # fmt: skip
        assert await asyncio.to_thread(reader.reply_end, message) == seen
        assert await asyncio.to_thread(reader.handled, message) == (number, seen)
    sam = await env.user(["supervisor"])
    await env.decide(sam, approval_id, "reject")
    assert (await asyncio.to_thread(reader.approval, str(approval_id)))[0] == "rejected"


async def test_any_other_database_is_refused_before_anything_is_written(
    env: Env, tmp_path: Path
) -> None:
    tickets = "SELECT count(*) FROM app.tickets"
    before = await one(env, tickets)
    path = tmp_path / "access.txt"
    url = env.owner.url.render_as_string(hide_password=False)
    with pytest.raises(RuntimeError, match="harborline_demo only"):
        await console.prepare(url, file=path, address=ADDRESS, clock=NOW)
    assert not path.exists()
    assert await one(env, tickets) == before
