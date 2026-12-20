"""Helpers of the M5.1c tests (owner notes of M5.1): deliver mail onto tickets through the real
webhook, close a ticket between webhook and worker, snapshot a ticket.

Everything runs on `IntakeEnv` (rolled-back transaction on the dev Postgres, fake models, no
network). The worker is the real job `worker.main.process_inbound_message` (`IntakeEnv.process`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from common.tickets.models import Ticket
from fakes.contacts import ANNA
from fakes.eml import build_eml
from fakes.intake_env import IntakeEnv

AUTO_HEADERS = {"Auto-Submitted": "auto-replied"}
BODY = "Hello,\n\nWhere is our order with PO NH-4471?\n"


async def deliver(
    env: IntakeEnv,
    mid: str,
    *,
    ticket: Ticket | None = None,
    in_reply_to: str | None = None,
    sender: str = ANNA,
    auth_results: tuple[str, ...] | None = None,
    extra_headers: dict[str, str] | None = None,
    body: str = BODY,
) -> dict[str, Any]:
    """POST one mail to the webhook; threads by the subject token of `ticket` or `In-Reply-To`.
    Returns the response JSON plus `rfc_message_id`."""
    rfc = f"<{mid}@nordhavn.example>"
    subject = f"Re: [{ticket.ref}] Order question" if ticket is not None else "Order question"
    raw = build_eml(
        message_id=rfc,
        subject=subject,
        sender=sender,
        in_reply_to=in_reply_to,
        references=in_reply_to,
        extra_headers=extra_headers,
        body=body,
        auth_results=auth_results,
    )
    response = await env.deliver(raw)
    assert response.status_code == 200, response.text
    ids: dict[str, Any] = response.json()
    ids["rfc_message_id"] = rfc
    return ids


async def close_ticket(env: IntakeEnv, ticket_id: str, *, days_ago: float = 1.0) -> None:
    """What a human (M7) or the worker's silent close does between webhook and worker."""
    ticket = await env.ticket(ticket_id)
    await env.age_ticket(ticket, days=days_ago, status="closed")


@dataclass(frozen=True)
class Snap:
    status: str
    status_reason: str | None
    priority: str | None
    sla_due_at: datetime | None
    primary_intent: str | None
    buyer_id: str | None
    flags: tuple[str, ...]
    updated_at: datetime


async def snap(env: IntakeEnv, ticket_id: Any) -> Snap:
    t = await env.ticket(ticket_id)
    return Snap(
        t.status,
        t.status_reason,
        t.priority,
        t.sla_due_at,
        t.primary_intent,
        t.buyer_id,
        tuple(t.flags),
        t.updated_at,
    )
