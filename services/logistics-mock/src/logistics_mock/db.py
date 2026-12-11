"""SQLAlchemy tables of schema `logistics` (own Alembic env; never the app's tables).

All timestamps are timestamptz (UTC). Rows are keyed by surrogate ids; `ref` is the stable seed
reference used for idempotent upserts."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    MetaData,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from common.db import NAMING_CONVENTION

LOGISTICS_SCHEMA = "logistics"


class LogisticsBase(DeclarativeBase):
    metadata = MetaData(schema=LOGISTICS_SCHEMA, naming_convention=NAMING_CONVENTION)


class ShipmentRow(LogisticsBase):
    __tablename__ = "shipment"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    ref: Mapped[str] = mapped_column(Text, unique=True)
    order_ref: Mapped[str] = mapped_column(Text)
    bl_number: Mapped[str] = mapped_column(Text, unique=True)
    carrier_booking_ref: Mapped[str] = mapped_column(Text, index=True)
    carrier: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(Text)
    pol: Mapped[str] = mapped_column(String(5))
    pod: Mapped[str] = mapped_column(String(5))
    vessel: Mapped[str] = mapped_column(Text)
    voyage: Mapped[str] = mapped_column(Text)
    delayed: Mapped[bool] = mapped_column(Boolean)


class EquipmentRow(LogisticsBase):
    __tablename__ = "equipment"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    ref: Mapped[str] = mapped_column(Text, unique=True)
    shipment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("logistics.shipment.id", ondelete="CASCADE"), index=True
    )
    container_number: Mapped[str] = mapped_column(String(11), index=True)
    iso_equipment_code: Mapped[str] = mapped_column(String(4))


class EventRow(LogisticsBase):
    __tablename__ = "event"
    __table_args__ = (
        CheckConstraint("event_type IN ('SHIPMENT', 'TRANSPORT', 'EQUIPMENT')", name="event_type"),
        CheckConstraint("classifier IN ('PLN', 'EST', 'ACT')", name="classifier"),
        CheckConstraint(
            "empty_indicator IS NULL OR empty_indicator IN ('EMPTY', 'LADEN')",
            name="empty_indicator",
        ),
        Index("ix_event_shipment_id_event_datetime", "shipment_id", "event_datetime"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    ref: Mapped[str] = mapped_column(Text, unique=True)
    shipment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("logistics.shipment.id", ondelete="CASCADE")
    )
    equipment_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("logistics.equipment.id", ondelete="CASCADE"), index=True
    )
    event_type: Mapped[str] = mapped_column(Text)
    classifier: Mapped[str] = mapped_column(String(3))
    code: Mapped[str] = mapped_column(String(4))
    event_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    event_created_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    location: Mapped[str] = mapped_column(String(5))
    empty_indicator: Mapped[str | None] = mapped_column(String(5))


class SimClockRow(LogisticsBase):
    """Single row (id = 1): the simulation clock."""

    __tablename__ = "sim_clock"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    now: Mapped[datetime] = mapped_column(DateTime(timezone=True))


__all__ = [
    "LOGISTICS_SCHEMA",
    "EquipmentRow",
    "EventRow",
    "LogisticsBase",
    "ShipmentRow",
    "SimClockRow",
]
