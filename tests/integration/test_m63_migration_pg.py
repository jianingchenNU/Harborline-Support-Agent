# ruff: noqa: PT018
"""M6.3 migration 0010: one claim per reply draft, and the HUMAN latch's notification kind.

Pin (`fakes/m63_env.py`): a partial unique index `uq_outbound_messages_reply_draft` on
`app.outbound_messages (draft_id) WHERE kind = 'reply'` makes "claim before send" safe against two
workers (the second claim fails); `app.notifications.kind` accepts `human_requested`. No new
column and no grant: the privilege snapshot of tests/integration/test_m54a_roles_pg.py is
unchanged. Needs `make up` and `make migrate`.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text

from fakes.m54a_pg import REPO, add_ticket_message, refused, rolled_back

pytestmark = pytest.mark.integration
MIGRATIONS = REPO / "migrations" / "versions"

DRAFT = (
    "INSERT INTO app.reply_drafts (id, ticket_id, message_id, version, kind, language, subject,"
    " body_text, paragraphs, status, author) VALUES (:id, :t, :m, 1, 'reply', 'en', '[HL-#1] x',"
    " 'b', CAST(:p AS jsonb), 'ready', 'agent')"
)
CLAIM = (
    "INSERT INTO app.outbound_messages (ticket_id, message_id, kind, template_version, to_addr,"
    " status, draft_id) VALUES (:t, :m, :kind, 'draft:1', 'anna.berg@nordhavn.example',"
    " 'sending', :d)"
)


def test_the_migration_file_chains_onto_0009_and_has_a_downgrade() -> None:
    files = sorted(MIGRATIONS.glob("*_0010_*.py"))
    assert len(files) == 1, files
    src = files[0].read_text(encoding="utf-8")
    assert 'revision: str = "0010"' in src and '"0009"' in src
    assert "def downgrade" in src and "uq_outbound_messages_reply_draft" in src
    assert "human_requested" in src


async def test_the_index_is_unique_partial_and_on_the_draft() -> None:
    async with rolled_back("owner") as c:
        (row,) = (
            await c.execute(
                text(
                    "SELECT indexdef FROM pg_indexes WHERE schemaname = 'app'"
                    " AND indexname = 'uq_outbound_messages_reply_draft'"
                )
            )
        ).all()
    definition = row[0].lower()
    assert "unique" in definition and "(draft_id)" in definition and "'reply'" in definition


async def _draft(c: Any) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    ticket_id, message_id = await add_ticket_message(c)
    draft_id = uuid.uuid4()
    await c.execute(
        text(DRAFT), {"id": draft_id, "t": ticket_id, "m": message_id, "p": json.dumps([])}
    )
    return ticket_id, message_id, draft_id


async def test_a_draft_can_be_claimed_once_as_a_reply() -> None:
    async with rolled_back("owner") as c:
        ticket_id, message_id, draft_id = await _draft(c)
        params = {"t": ticket_id, "m": message_id, "kind": "reply", "d": draft_id}
        await c.execute(text(CLAIM), params)
        assert await refused(c, CLAIM, **params)  # a second claim of the same draft


async def test_the_worker_may_claim_and_nobody_else_may_double_claim() -> None:
    async with rolled_back("worker") as c:
        ticket_id, message_id = await add_ticket_message(c)
        draft_id = uuid.uuid4()
        await c.execute(
            text(DRAFT), {"id": draft_id, "t": ticket_id, "m": message_id, "p": json.dumps([])}
        )
        params = {"t": ticket_id, "m": message_id, "kind": "reply", "d": draft_id}
        await c.execute(text(CLAIM), params)
        await c.execute(
            text("UPDATE app.outbound_messages SET status = 'failed' WHERE draft_id = :d"),
            {"d": draft_id},
        )
        assert await refused(c, CLAIM, **params)  # a failed claim is still the draft's one


async def test_other_kinds_are_not_constrained_by_the_index() -> None:
    """Holding replies keep their own unique index (one per ticket); a draft-less row is free."""
    async with rolled_back("owner") as c:
        ticket_id, message_id, draft_id = await _draft(c)
        hold = {"t": ticket_id, "m": message_id, "kind": "holding_reply", "d": draft_id}
        await c.execute(text(CLAIM), hold)
        await c.execute(text(CLAIM), {**hold, "kind": "reply"})  # one reply beside it is fine


async def test_notifications_accept_the_human_requested_kind() -> None:
    async with rolled_back("worker") as c:
        ticket_id, _ = await add_ticket_message(c)
        await c.execute(
            text(
                "INSERT INTO app.notifications (recipient, kind, ticket_id)"
                " VALUES ('pool:specialist', 'human_requested', :t)"
            ),
            {"t": ticket_id},
        )
        assert await refused(
            c,
            "INSERT INTO app.notifications (recipient, kind, ticket_id)"
            " VALUES ('pool:specialist', 'not_a_kind', :t)",
            t=ticket_id,
        )
