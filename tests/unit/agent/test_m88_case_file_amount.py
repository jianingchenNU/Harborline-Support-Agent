"""M8.8: the case file of an escalation says how much money the proposed action would move."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from agent.nodes.escalate import case_file_payload
from api.console.tickets import _case_file  # pyright: ignore[reportPrivateUsage]
from common.money import Money


def test_the_amount_of_a_proposed_refund_is_stored_and_shown() -> None:
    now = datetime(2026, 12, 24, tzinfo=UTC)
    amount = {"amount_minor": 240_000, "currency": "EUR"}
    refund = {
        "action_type": "issue_refund", "tier": "R3", "so_no": "SO-2026-01842",
        "payload": {"so_no": "SO-2026-01842", "amount": amount}, "idempotency_key": "k",
    }  # fmt: skip
    state: Any = {"message_id": str(uuid.uuid4()), "proposed_actions": [refund]}
    ticket: Any = SimpleNamespace(ticket_no=1, buyer_id="B-1", contact_id=None, flags=[])
    message: Any = SimpleNamespace(received_at=now)
    headers = {"from_header": "a@b.example", "reply_to": None, "authentication_results": None}
    payload = case_file_payload(
        state, ticket=ticket, message=message, headers=headers, reasons=["sanctions_hit"]
    )
    row: Any = SimpleNamespace(
        id=uuid.uuid4(), message_id=uuid.uuid4(), created_at=now, reasons=[], payload=payload
    )
    (shown,) = _case_file(row).proposed_actions
    assert shown.amount == Money(amount_minor=240_000, currency="EUR")
