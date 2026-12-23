"""Neutral seed records: the JSONL contract in `data/build/*.jsonl` (data.md §2).

Written by `data/transform_online_retail.py`; read by `FakeErpAdapter`, `data/seed_odoo.py`
and the logistics loader, so CI and Odoo see identical business data
(erp-integration.md §8). Money is int minor units + ISO-4217 currency; datetimes are aware
UTC; every record has a stable `ref` (Odoo `x_seed_ref`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, StrictInt

from common.money import minor_units

OrderStatus = Literal[
    "PENDING_DEPOSIT",
    "IN_PRODUCTION",
    "READY_TO_SHIP",
    "SHIPPED",
    "ARRIVED",
    "DELIVERED",
    "CANCELLED",
]
PaymentTerms = Literal["30/70 T/T", "100% T/T before shipment", "L/C at sight"]
Incoterm = Literal["EXW", "FOB", "CIF", "DAP", "DDP"]
BuyerFlag = Literal["vip", "credit_hold"]
EventType = Literal["SHIPMENT", "TRANSPORT", "EQUIPMENT"]
Classifier = Literal["PLN", "EST", "ACT"]
ShipMode = Literal["SEA_FCL", "SEA_LCL", "AIR", "EXPRESS"]
DocType = Literal["PI", "CI", "PL", "BL_COPY", "COO"]


def _currency(v: str) -> str:
    minor_units(v)  # raises UnknownCurrencyError for unsupported codes
    return v


def _utc(v: datetime) -> datetime:
    offset = v.utcoffset()
    if offset is None or offset.total_seconds() != 0:
        raise ValueError("datetimes must be UTC")
    return v


Currency = Annotated[str, AfterValidator(_currency)]
UtcDatetime = Annotated[AwareDatetime, AfterValidator(_utc)]
Minor = StrictInt


class SeedRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=False)

    ref: str


class FxRate(SeedRecord):
    currency: Currency
    units_per_usd: str  # Decimal as string: units of `currency` per 1 USD; USD == "1"


class Product(SeedRecord):
    sku: str
    name: str
    list_price_usd_minor: Minor
    moq: StrictInt
    carton_qty: StrictInt
    hs_code: str | None
    certifications: list[str]
    category: str


class Buyer(SeedRecord):
    name: str
    country: str
    currency: Currency
    payment_terms: PaymentTerms
    incoterm: Incoterm
    flags: list[BuyerFlag]
    # May pay by L/C at sight (only these buyers get L/C orders); `payment_terms` stays the default.
    lc_capable: bool = False


class Contact(SeedRecord):
    buyer_ref: str
    name: str
    email: str
    verified: bool


class Order(SeedRecord):
    so_no: str
    buyer_ref: str
    po_no: str
    date_order: UtcDatetime
    currency: Currency
    incoterm: Incoterm
    payment_terms: PaymentTerms
    status: OrderStatus
    amount_total_minor: Minor
    # M6.2a: the ship-to country (ISO code) and consignee name; absent in the M1 seed (None)
    ship_to_country: str | None = None
    consignee: str | None = None


class OrderLine(SeedRecord):
    order_ref: str
    product_ref: str
    qty: StrictInt
    price_unit_minor: Minor
    subtotal_minor: Minor


class Invoice(SeedRecord):
    order_ref: str
    kind: Literal["deposit", "balance", "commercial"]
    date: UtcDatetime
    currency: Currency
    amount_minor: Minor


class Payment(SeedRecord):
    invoice_ref: str
    date: UtcDatetime
    currency: Currency
    amount_minor: Minor
    anomaly: Literal["late", "overpaid", "partial"] | None


class CreditNote(SeedRecord):
    order_ref: str
    date: UtcDatetime
    currency: Currency
    amount_minor: Minor
    reason: str
    source_invoice: str


class Shipment(SeedRecord):
    order_ref: str
    bl_number: str
    carrier_booking_ref: str
    carrier: str
    mode: ShipMode
    pol: str
    pod: str
    vessel: str
    voyage: str
    delayed: bool


class Equipment(SeedRecord):
    shipment_ref: str
    container_number: str
    iso_equipment_code: Literal["22G1", "42G1", "45G1"]


class Event(SeedRecord):
    shipment_ref: str
    event_type: EventType
    classifier: Classifier
    code: str
    event_datetime: UtcDatetime
    location: str
    empty_indicator: Literal["EMPTY", "LADEN"] | None
    equipment_ref: str | None


class Document(SeedRecord):
    order_ref: str
    doc_type: DocType
    number: str
    issued_at: UtcDatetime


SEED_FILES: dict[str, type[SeedRecord]] = {
    "fx_rates": FxRate,
    "products": Product,
    "buyers": Buyer,
    "contacts": Contact,
    "orders": Order,
    "order_lines": OrderLine,
    "invoices": Invoice,
    "payments": Payment,
    "credit_notes": CreditNote,
    "shipments": Shipment,
    "equipment": Equipment,
    "events": Event,
    "documents": Document,
}

__all__ = [
    "SEED_FILES",
    "Buyer",
    "Contact",
    "CreditNote",
    "Document",
    "Equipment",
    "Event",
    "FxRate",
    "Invoice",
    "Order",
    "OrderLine",
    "Payment",
    "Product",
    "SeedRecord",
    "Shipment",
]
