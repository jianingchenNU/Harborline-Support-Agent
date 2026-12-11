"""logistics: shipment, equipment, event, sim_clock (schema `logistics`, timestamptz UTC).

Revision ID: l0001
Revises:
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "l0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "logistics"


def upgrade() -> None:
    op.create_table(
        "shipment",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("ref", sa.Text(), nullable=False),
        sa.Column("order_ref", sa.Text(), nullable=False),
        sa.Column("bl_number", sa.Text(), nullable=False),
        sa.Column("carrier_booking_ref", sa.Text(), nullable=False),
        sa.Column("carrier", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("pol", sa.String(length=5), nullable=False),
        sa.Column("pod", sa.String(length=5), nullable=False),
        sa.Column("vessel", sa.Text(), nullable=False),
        sa.Column("voyage", sa.Text(), nullable=False),
        sa.Column("delayed", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_shipment"),
        sa.UniqueConstraint("ref", name="uq_shipment_ref"),
        sa.UniqueConstraint("bl_number", name="uq_shipment_bl_number"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_logistics_shipment_carrier_booking_ref",
        "shipment",
        ["carrier_booking_ref"],
        schema=SCHEMA,
    )
    op.create_table(
        "sim_clock",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("now", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_sim_clock_single_row")),
        sa.PrimaryKeyConstraint("id", name="pk_sim_clock"),
        schema=SCHEMA,
    )
    op.create_table(
        "equipment",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("ref", sa.Text(), nullable=False),
        sa.Column("shipment_id", sa.BigInteger(), nullable=False),
        sa.Column("container_number", sa.String(length=11), nullable=False),
        sa.Column("iso_equipment_code", sa.String(length=4), nullable=False),
        sa.ForeignKeyConstraint(
            ["shipment_id"],
            [f"{SCHEMA}.shipment.id"],
            name="fk_equipment_shipment_id_shipment",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_equipment"),
        sa.UniqueConstraint("ref", name="uq_equipment_ref"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_logistics_equipment_container_number",
        "equipment",
        ["container_number"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_logistics_equipment_shipment_id", "equipment", ["shipment_id"], schema=SCHEMA
    )
    op.create_table(
        "event",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("ref", sa.Text(), nullable=False),
        sa.Column("shipment_id", sa.BigInteger(), nullable=False),
        sa.Column("equipment_id", sa.BigInteger(), nullable=True),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("classifier", sa.String(length=3), nullable=False),
        sa.Column("code", sa.String(length=4), nullable=False),
        sa.Column("event_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("event_created_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("location", sa.String(length=5), nullable=False),
        sa.Column("empty_indicator", sa.String(length=5), nullable=True),
        sa.CheckConstraint(
            "event_type IN ('SHIPMENT', 'TRANSPORT', 'EQUIPMENT')", name=op.f("ck_event_event_type")
        ),
        sa.CheckConstraint("classifier IN ('PLN', 'EST', 'ACT')", name=op.f("ck_event_classifier")),
        sa.CheckConstraint(
            "empty_indicator IS NULL OR empty_indicator IN ('EMPTY', 'LADEN')",
            name=op.f("ck_event_empty_indicator"),
        ),
        sa.ForeignKeyConstraint(
            ["shipment_id"],
            [f"{SCHEMA}.shipment.id"],
            name="fk_event_shipment_id_shipment",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["equipment_id"],
            [f"{SCHEMA}.equipment.id"],
            name="fk_event_equipment_id_equipment",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_event"),
        sa.UniqueConstraint("ref", name="uq_event_ref"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_event_shipment_id_event_datetime",
        "event",
        ["shipment_id", "event_datetime"],
        schema=SCHEMA,
    )
    op.create_index("ix_logistics_event_equipment_id", "event", ["equipment_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_table("event", schema=SCHEMA)
    op.drop_table("equipment", schema=SCHEMA)
    op.drop_table("sim_clock", schema=SCHEMA)
    op.drop_table("shipment", schema=SCHEMA)
