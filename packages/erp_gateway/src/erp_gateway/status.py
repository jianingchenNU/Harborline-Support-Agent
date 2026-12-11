"""Order status derivation (contracts/erp-integration.md §6) — one pure function.

Only ACT logistics events move the status; PLN/EST are forecasts. First matching rule wins:
cancelled → delivered → arrived → shipped → on hold → ready to ship → pending deposit →
in production. A credit hold stops pre-shipment progress; physical milestones still win.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict

OrderStatus = Literal[
    "PENDING_DEPOSIT",
    "IN_PRODUCTION",
    "READY_TO_SHIP",
    "SHIPPED",
    "ARRIVED",
    "DELIVERED",
    "CANCELLED",
    "ON_HOLD",
]
PickingState = Literal["draft", "waiting", "confirmed", "assigned", "done", "cancel"]


class ErpOrderState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    state: Literal["sale", "cancel"]
    deposit_required: bool
    deposit_paid: bool
    picking_state: PickingState | None
    credit_hold: bool = False


class Milestone(BaseModel):
    """One logistics (DCSA T&T) event as the gateway sees it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_type: Literal["SHIPMENT", "TRANSPORT", "EQUIPMENT"]
    classifier: Literal["PLN", "EST", "ACT"]
    code: str
    location: str
    empty_indicator: Literal["EMPTY", "LADEN"] | None = None
    event_datetime: AwareDatetime
    created_at: AwareDatetime


def _has_act(
    events: Sequence[Milestone],
    event_type: str,
    code: str,
    location: str | None,
    *,
    laden: bool = False,
) -> bool:
    if location is None:
        return False
    return any(
        e.classifier == "ACT"
        and e.event_type == event_type
        and e.code == code
        and e.location == location
        and (not laden or e.empty_indicator == "LADEN")
        for e in events
    )


def derive_order_status(
    erp: ErpOrderState, events: Sequence[Milestone], *, pol: str | None, pod: str | None
) -> OrderStatus:
    if erp.state == "cancel":
        return "CANCELLED"
    if erp.picking_state == "done" and _has_act(events, "EQUIPMENT", "GTOT", pod, laden=True):
        return "DELIVERED"
    if _has_act(events, "TRANSPORT", "ARRI", pod):
        return "ARRIVED"
    if _has_act(events, "TRANSPORT", "DEPA", pol):
        return "SHIPPED"
    if erp.credit_hold:
        return "ON_HOLD"
    if erp.picking_state in ("assigned", "done"):
        return "READY_TO_SHIP"
    if erp.deposit_required and not erp.deposit_paid:
        return "PENDING_DEPOSIT"
    return "IN_PRODUCTION"


__all__ = ["ErpOrderState", "Milestone", "OrderStatus", "PickingState", "derive_order_status"]
