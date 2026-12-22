"""M6 gate round 3: the earlier buyer messages are read in the order received.

`agent.sop.context.buyer_thread_text` joins THIS message and the ticket's earlier verified inbound
messages of the same buyer. Without an ORDER BY the order of the earlier ones is the planner's,
so the text (and everything built from it) can change between runs. The required order is
`received_at`, then `id`.

One ticket, own ids, three earlier messages inserted in another order than received, two with the
same `received_at`; read under the planner settings of the chunk-order test. Everything happens in
the env's rolled-back transaction; no row is left behind.
"""

from __future__ import annotations

import itertools
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import text

from agent.sop.context import buyer_thread_text
from common.tickets.models import Message
from fakes.intake_env import IntakeEnv

pytestmark = pytest.mark.integration

SETTINGS = [
    "enable_hashjoin",
    "enable_nestloop",
    "enable_mergejoin",
    "enable_seqscan",
    "enable_indexscan",
    "enable_bitmapscan",
]
BUYER = "B-m6g3-order-own"


def message(env: IntakeEnv, ticket: Any, tag: str, mid: str, minutes: int) -> Message:
    return Message(
        id=uuid.UUID(mid),
        ticket_id=ticket.id,
        direction="inbound",
        message_id=f"<{tag}-{uuid.uuid4().hex[:8]}@m6g3.example>",
        from_addr="anna.berg@nordhavn.example",
        to_addrs=["support@harborline.example"],
        subject=f"S-{tag}",
        body_text=f"B-{tag}",
        received_at=env.now - timedelta(minutes=minutes),
        sender_verified=True,
        buyer_id=BUYER,
    )


async def planner(env: IntakeEnv, off: tuple[str, ...]) -> None:
    async with env.factory() as s:  # session-level settings on the env's one connection
        for name in SETTINGS:
            await s.execute(
                text("SELECT set_config(:n, :v, false)"),
                {"n": name, "v": "off" if name in off else "on"},
            )
        await s.commit()


async def read_order(env: IntakeEnv, ticket: Any, current: Message) -> list[str]:
    ctx = SimpleNamespace(session=env.factory)
    joined = await buyer_thread_text(
        ctx,  # type: ignore[arg-type]
        {"message_id": str(current.id), "ticket_id": str(ticket.id)},  # type: ignore[arg-type]
    )
    assert joined is not None
    return [line[2:] for line in joined.split("\n") if line.startswith("B-")]


async def test_the_earlier_messages_are_joined_by_received_at_then_id_whatever_the_plan(
    intake: IntakeEnv,
) -> None:
    ticket = await intake.add_ticket(status="awaiting_customer", buyer_id=BUYER)
    current = message(intake, ticket, "now", "00000000-0000-4000-8000-0000000000aa", 0)
    late_tie_high = message(intake, ticket, "tie-high", "ffffffff-0000-4000-8000-000000000001", 30)
    early = message(intake, ticket, "early", "7777777a-0000-4000-8000-000000000002", 90)
    late_tie_low = message(intake, ticket, "tie-low", "00000001-0000-4000-8000-000000000003", 30)
    async with intake.factory() as s:  # inserted in an order that is not the order received
        for m in (current, late_tie_high, early, late_tie_low):
            s.add(m)
            await s.flush()
        await s.commit()
    required = ["now", "early", "tie-low", "tie-high"]
    plans = [
        (),
        *itertools.chain.from_iterable(itertools.combinations(SETTINGS, k) for k in (1, 2)),
    ]
    try:
        for off in plans:
            await planner(intake, off)
            assert await read_order(intake, ticket, current) == required, off
    finally:
        await planner(intake, ())
