# ruff: noqa: F811, F401
"""M7 gate round 2, the matrix of open needs (rows): the graph's own send, and which record counts.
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


def test_the_reasons_come_from_the_code() -> None:
    assert len(CODE_REASONS) >= 40
    assert set(CODE_REASONS) >= RELEASABLE | {"action_blocked", "approval_rejected"}


@pytest.mark.parametrize("sender", ["graph_reply", "graph_question"])
@pytest.mark.parametrize("reason", REASONS)
async def test_after_the_graphs_own_send(env: Env, reason: str | None, sender: str) -> None:
    kind = sender.removeprefix("graph_")
    drafts = ["held", "discarded", "none"] if reason in RELEASABLE else ["none"]
    wrong: list[str] = []
    cells = 0
    for record in ("brought", "later", "pending", "still_in_review"):
        for order in ORDERS:
            for draft in drafts:
                for has_id in (True, False):
                    keep = kept(sender, reason, record, draft, has_id)
                    if keep is None or (not has_id and draft != "none"):
                        continue
                    cells += 1
                    got = await graph_cell(env, kind, reason, record, order, draft, has_id)
                    want = ("human_review", reason or "unspecified") if keep else ENDED[kind]
                    if got != want:
                        cell = f"{record} {order} draft={draft} id={has_id}"
                        wrong.append(f"{cell}: {got}, want {want}")
    assert wrong == [], f"{len(wrong)} of {cells} cells:\n" + "\n".join(wrong)


# --- which record counts -------------------------------------------------------------------------
@pytest.mark.parametrize("sender", ["released_reply", "graph_reply"])
@pytest.mark.parametrize(
    ("records", "keeps"),
    [
        (("missing_data", "autonomy_review"), False),
        (("autonomy_review", "missing_data"), True),
        (("action_blocked", "decline_review"), False),
    ],
)
@pytest.mark.parametrize("first", ["requested", "status"])
async def test_only_the_newest_record_of_a_message_counts(
    env: Env, sender: str, records: tuple[str, str], keeps: bool, first: str
) -> None:
    """The older one is a `review_requested` event, or the move into review."""
    who = await env.user(["specialist"])
    older, newer = records
    released = sender == "released_reply"
    ticket, message, draft = await held_ticket(
        env, status="human_review" if released else "in_progress"
    )
    status = "released" if released else "ready"
    await env.owner_sql("UPDATE app.reply_drafts SET status = :s WHERE id = :d", s=status, d=draft)
    other = await add_message(env, ticket, -30)
    if first == "status":
        await status_record(env, ticket, "new", "human_review", older, other)
    else:
        await requested(env, ticket, other, older)
    await requested(env, ticket, other, newer)
    if released:
        await decide(env, who, ticket, draft, "release", 4)
        assert await ReleaseWorker(env).run(draft) == "sent"
    else:
        state: Any = {
            "ticket_id": str(ticket),
            "message_id": str(message),
            "draft": {"kind": "reply"},
            "reply_sent": {},
        }
        factory = async_sessionmaker(env.owner, expire_on_commit=False)
        async with factory() as session, session.begin():
            row = await session.get_one(Ticket, ticket, with_for_update=True)
            await update_ticket.resolve(session, state, row)
    assert (await ticket_of(env, ticket))["status"] == ("human_review" if keeps else "resolved")


@pytest.mark.parametrize(
    ("draft", "keeps"),
    [
        ("held", True),
        ("approved_and_held", True),
        ("held_again_after_a_release", True),
        ("released", False),
        ("discarded", False),
        ("superseded_by_a_ready_one", False),
    ],
)
async def test_the_graph_asks_whether_the_other_reply_is_still_held(
    env: Env, draft: str, keeps: bool
) -> None:
    who = await env.user(["specialist"])
    ticket, message, own = await held_ticket(env, status="in_progress", status_reason=None)
    await env.owner_sql("UPDATE app.reply_drafts SET status = 'ready' WHERE id = :d", d=own)
    other = await add_message(env, ticket, -30)
    status = {
        "approved_and_held": "approved",
        "released": "released",
        "discarded": "discarded",
    }.get(draft, "held")
    made = await add_draft(env, ticket, other, -28, status=status)
    await hold(env, ticket, made, "autonomy_review", -27)
    if draft in ("released", "discarded", "held_again_after_a_release"):
        await decide(env, who, ticket, made, "discard" if draft == "discarded" else "release", -26)
    if draft == "held_again_after_a_release":
        await hold(env, ticket, made, "reply_rate_limited", -25)
    if draft == "superseded_by_a_ready_one":
        await env.owner_sql(
            "UPDATE app.reply_drafts SET status = 'superseded' WHERE id = :d", d=made
        )
        await add_draft(env, ticket, other, -20, version=2, status="ready")
    await requested(env, ticket, other, "autonomy_review")
    state: Any = {
        "ticket_id": str(ticket),
        "message_id": str(message),
        "draft": {"kind": "reply"},
        "reply_sent": {},
    }
    factory = async_sessionmaker(env.owner, expire_on_commit=False)
    async with factory() as session, session.begin():
        row = await session.get_one(Ticket, ticket, with_for_update=True)
        await update_ticket.resolve(session, state, row)
    assert (await ticket_of(env, ticket))["status"] == ("human_review" if keeps else "resolved")
