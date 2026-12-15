"""Domain records of the logistics mock.

Shipments and equipment reuse the neutral seed models (`erp_gateway.seed`); events add
`event_created_datetime`, which drives visibility against the simulation clock."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from erp_gateway.seed import Classifier, Equipment, EventType, Shipment, UtcDatetime

EmptyIndicator = Literal["EMPTY", "LADEN"]

# DCSA T&T 2.2 enums (EVENT_DOMAIN 1.0.4 / tnt.json), used to validate query parameters.
EVENT_TYPES: frozenset[str] = frozenset({"SHIPMENT", "TRANSPORT", "EQUIPMENT"})
TRANSPORT_EVENT_TYPE_CODES: frozenset[str] = frozenset({"ARRI", "DEPA"})
EQUIPMENT_EVENT_TYPE_CODES: frozenset[str] = frozenset(
    {"LOAD", "DISC", "GTIN", "GTOT", "STUF", "STRP", "PICK", "DROP", "INSP", "RSEA", "RMVD"}
)
SHIPMENT_EVENT_TYPE_CODES: frozenset[str] = frozenset(
    {
        "RECE",
        "DRFT",
        "PENA",
        "PENU",
        "REJE",
        "APPR",
        "ISSU",
        "SURR",
        "SUBM",
        "VOID",
        "CONF",
        "REQS",
        "CMPL",
        "HOLD",
        "RELS",
    }
)


class SimEvent(BaseModel):
    """One DCSA event as stored by the mock (PLN/EST from the seed, ACT from the simulator)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str
    shipment_ref: str
    equipment_ref: str | None
    event_type: EventType
    classifier: Classifier
    code: str
    event_datetime: UtcDatetime
    event_created_datetime: UtcDatetime
    location: str
    empty_indicator: EmptyIndicator | None


__all__ = [
    "EQUIPMENT_EVENT_TYPE_CODES",
    "EVENT_TYPES",
    "SHIPMENT_EVENT_TYPE_CODES",
    "TRANSPORT_EVENT_TYPE_CODES",
    "EmptyIndicator",
    "Equipment",
    "Shipment",
    "SimEvent",
]
