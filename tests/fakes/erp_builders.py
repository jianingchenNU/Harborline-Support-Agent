"""Small builders/helpers for ERP gateway tests (M1.5). Test-only."""

from __future__ import annotations

import inspect
from datetime import UTC, date, datetime
from typing import Any

from erp_gateway.status import ErpOrderState, Milestone

POL = "CNSHA"
POD = "DKAAR"
BL = "HLBN26110457"


def utc(y: int, m: int, d: int, h: int = 0, mi: int = 0) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=UTC)


def milestone(
    event_type: str,
    classifier: str,
    code: str,
    location: str,
    at: datetime,
    created_at: datetime | None = None,
    empty: str | None = None,
) -> Milestone:
    return Milestone.model_validate(
        {
            "event_type": event_type,
            "classifier": classifier,
            "code": code,
            "location": location,
            "empty_indicator": empty,
            "event_datetime": at,
            "created_at": created_at or at,
        }
    )


def state(
    *,
    state: str = "sale",
    deposit_required: bool = True,
    deposit_paid: bool = True,
    picking: str | None = "confirmed",
    credit_hold: bool = False,
) -> ErpOrderState:
    return ErpOrderState.model_validate(
        {
            "state": state,
            "deposit_required": deposit_required,
            "deposit_paid": deposit_paid,
            "picking_state": picking,
            "credit_hold": credit_hold,
        }
    )


async def maybe_await(value: Any) -> Any:
    """Test hooks (`set_order_state`, `add_event`, ...) may be sync or async; accept both."""
    if inspect.isawaitable(value):
        return await value
    return value


def day(d: date) -> str:
    return d.isoformat()


def idem_key(label: str = "t") -> str:
    """A fresh idempotency key. Odoo state is shared and persistent across runs, so a key must
    never repeat between tests or runs."""
    import uuid

    return f"{label}-{uuid.uuid4().hex}"
