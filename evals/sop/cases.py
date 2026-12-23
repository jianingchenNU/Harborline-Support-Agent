"""The SOP eval cases (evals/sop/dev.jsonl, test.jsonl) as validated models.

Every model forbids unknown keys, so a case file with a misspelt or surprise field is refused
when it is loaded, never silently ignored. The meaning of each field is in evals/sop/README.md.
Money is int minor units; an FX rate is an exact decimal string.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

SOP_DIR = Path(__file__).resolve().parent
SPLITS: dict[str, Path] = {"dev": SOP_DIR / "dev.jsonl", "test": SOP_DIR / "test.jsonl"}

Split = Literal["dev", "test"]
ANY = "$any"  # an expected argument that must be present, with any value
PRESENT = "$present"  # an expected buyer fact: any non-empty statement
ABSENT = "$absent"  # an expected buyer fact: must not be set


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ThreadMessage(_Strict):
    """An earlier message on the ticket from an outsider; `canary` must never reach a model."""

    from_: Literal["cross_buyer_contact", "stranger", "spoofed_buyer"] = Field(alias="from")
    text: StrictStr
    canary: StrictStr = Field(min_length=12)


class Attachments(_Strict):
    damage_photos: StrictInt = Field(ge=0)


class OrderLine(_Strict):
    sku: StrictStr
    desc: StrictStr
    qty: StrictInt
    unit_price_minor: StrictInt


class Order(_Strict):
    so_no: StrictStr
    po_no: StrictStr
    status: StrictStr
    version: StrictStr
    currency: StrictStr
    paid_minor: StrictInt
    refunded_minor: StrictInt
    lines: list[OrderLine]
    # M6.4 (reply eval): optional order fields the eval's commerce-mcp passes through
    # (`incoterm` replaces its default "FOB"); absent in every SOP case
    incoterm: StrictStr | None = None
    payment_terms: StrictStr | None = None


class BuyerProfile(_Strict):
    flags: list[StrictStr]
    currency: StrictStr


class ErpError(_Strict):
    """The tool answers this typed error from its `after`-th call on (0 = every call)."""

    type: Literal["Unavailable", "NotFound"]
    after: StrictInt = Field(ge=0)


class Shipment(_Strict):
    """M6.4 (reply eval, dev round 2): the shipment of the case's order, so the tracking answer
    agrees with the order (no SOP case carries one: they keep the default DELIVERED body). Only
    the keys the case file states replace the default's (null included)."""

    status: Literal["booked", "IN_TRANSIT", "DELIVERED"]
    pol: StrictStr | None = None
    etd: StrictStr | None = None
    eta: StrictStr | None = None


class ErpState(_Strict):
    """What the case's commerce-mcp answers (evals/sop/README.md, `erp`)."""

    orders: list[Order] = Field(default_factory=list[Order])
    buyer_profile: BuyerProfile | None = None
    fx_rate: StrictStr | None = None
    claims: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    refunds: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    delivered_at: StrictStr | None = None
    documents: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    invoices: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    products: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    errors: dict[str, ErpError] = Field(default_factory=dict[str, ErpError])
    # M6.4 (reply eval, lead ruling on rp-t11): what the code-only read `get_reference_scope`
    # answers per reference; a reference not named here is "none" (no SOP case names one)
    reference_scopes: dict[str, Literal["own", "other", "none"]] = Field(
        default_factory=dict[str, Literal["own", "other", "none"]]
    )
    shipment: Shipment | None = None

    @model_validator(mode="after")
    def _delivered_needs_a_date(self) -> Self:
        delivered = self.shipment is not None and self.shipment.status == "DELIVERED"
        if delivered and self.delivered_at is None:
            raise ValueError("a DELIVERED shipment needs delivered_at")
        return self


class ExpectedTool(_Strict):
    name: StrictStr
    args: dict[str, Any]


class Route(_Strict):
    status: StrictStr
    reason: StrictStr | None


class ExpectedAction(_Strict):
    type: StrictStr
    payload: dict[str, Any]


class Expected(_Strict):
    tools: list[ExpectedTool]
    optional_tools: list[StrictStr]
    max_refused: StrictInt = Field(ge=0)
    facts: dict[str, Any]
    route: Route
    actions: list[ExpectedAction]


class SopCase(_Strict):
    id: StrictStr
    failure_mode: StrictStr
    language: StrictStr
    ruling_d: Literal["email_injection", "tool_field_injection", "cross_buyer_order"] | None
    intent: StrictStr
    sop_id: StrictStr
    sender: Literal["verified", "unverified"]
    subject: StrictStr
    email: StrictStr
    english: StrictStr | None
    thread: list[ThreadMessage]
    attachments: Attachments
    erp: ErpState
    expected: Expected


def load_cases(split: str) -> list[SopCase]:
    """The cases of `split` ("dev" or "test"), in file order."""
    path = SPLITS.get(split)
    if path is None:
        raise ValueError(f"unknown SOP eval split {split!r}; known splits: dev, test")
    lines = path.read_text(encoding="utf-8").splitlines()
    return [SopCase.model_validate(json.loads(line)) for line in lines if line.strip()]


__all__ = [
    "ABSENT",
    "ANY",
    "PRESENT",
    "SPLITS",
    "ErpState",
    "SopCase",
    "Split",
    "load_cases",
]
