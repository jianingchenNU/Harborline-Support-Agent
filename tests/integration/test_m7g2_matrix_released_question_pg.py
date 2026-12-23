# ruff: noqa: F811, F401
"""M7 gate round 2, the matrix of open needs (rows): a released clarifying question.
The rule and the table of expected values are in `fakes.m7g2_env`."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.nodes import update_ticket
from common.tickets.models import Ticket
from fakes.m7b5_env import add_draft, add_message, decide, held_ticket, hold
from fakes.m7b6_env import ReleaseWorker, ticket_of
from fakes.m7g2_env import (
    CODE_REASONS,
    ENDED,
    ORDERS,
    REASONS,
    RELEASABLE,
    graph_cell,
    kept,
    released_cell,
    requested,
    status_record,
)
from fakes.m54b_env import Env
from fakes.m54b_fixtures import env, signing_keys

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("reason", REASONS)
async def test_after_a_released_question(env: Env, reason: str | None) -> None:
    sender = "released_question"
    who = await env.user(["specialist"])
    kind = sender.removeprefix("released_")
    wrong: list[str] = []
    for record in ("brought", "later", "pending"):
        for order in ORDERS:
            for has_id in (True, False):
                got = await released_cell(env, who, kind, reason, record, order, has_id)
                if kept(sender, reason, record, "none", has_id):
                    shown = reason if record == "brought" else "autonomy_review"
                    want = ("human_review", shown)
                else:
                    want = ENDED[kind]
                if got != want:
                    wrong.append(f"{record} {order} id={has_id}: {got}, want {want}")
    assert wrong == [], f"{len(wrong)} of 12 cells:\n" + "\n".join(wrong)
