"""Live flows on SEEDED HISTORICAL orders (`make test-odoo` only, marker `odoo`).

The seed writes stock/order states with SQL, bypassing the ORM, so the addon helpers and
`action_cancel` must also work on those rows, not just on orders created through the ORM. The
orders are picked from the seed build (`$HL_SEED_BUILD_DIR`, default `data/build`) by seed status,
the same source `OdooArranger` uses. Not deterministic: needs the seeded Odoo container.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from common.errors import Conflict
from erp_gateway.models import RmaLineInput
from erp_gateway.protocol import ErpGateway
from fakes.erp_backends import make_odoo
from fakes.erp_builders import idem_key

pytestmark = pytest.mark.odoo

# Fixture orders owned by other contract tests; never touched here.
RESERVED_SOS = {"SO-2026-01842", "SO-2026-02002", "SO-2026-02003"}
PRE_SHIPMENT = ("IN_PRODUCTION", "READY_TO_SHIP")


def _build_dir() -> Path:
    return Path(os.environ.get("HL_SEED_BUILD_DIR", "data/build"))


def _rows(name: str) -> list[dict[str, Any]]:
    path = _build_dir() / name
    assert path.exists(), f"seed build file {path} missing (run make seed)"
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _seeded(statuses: tuple[str, ...]) -> list[dict[str, Any]]:
    held = {b["ref"] for b in _rows("buyers.jsonl") if "credit_hold" in b["flags"]}
    found = [
        o
        for o in _rows("orders.jsonl")
        if o["status"] in statuses and o["buyer_ref"] not in held and o["so_no"] not in RESERVED_SOS
    ]
    assert found, f"no seeded order with status in {statuses}"
    return found


def _stale(version: str) -> str:
    return "0" if version != "0" else "1"


@pytest.fixture
async def odoo_gateway() -> AsyncIterator[ErpGateway]:
    # Seeded orders reference seeded B/Ls: the logistics fake must know those shipments.
    erp, _logistics, client = make_odoo(logistics_dir=_build_dir())
    try:
        yield erp
    finally:
        await client.aclose()


async def test_rma_on_a_seeded_delivered_order(odoo_gateway: ErpGateway) -> None:
    seeded = _seeded(("DELIVERED",))[0]
    buyer, so = seeded["buyer_ref"], seeded["so_no"]
    before = await odoo_gateway.get_order(buyer, so)
    line = next(ln for ln in before.lines if ln.qty >= 1)

    rma = await odoo_gateway.create_rma(
        buyer,
        so,
        expected_version=before.version,
        lines=[RmaLineInput(sku=line.sku, qty=1)],
        reason_code="damaged",
        idempotency_key=idem_key(),
    )

    after = await odoo_gateway.get_order(buyer, so)
    assert rma.so_no == so
    assert rma.rma_id
    assert rma.state
    assert [(ln.sku, ln.qty) for ln in rma.lines] == [(line.sku, 1)]
    assert after.version != before.version
    assert rma.order_version == after.version


async def test_cancel_a_seeded_pre_shipment_order(odoo_gateway: ErpGateway) -> None:
    candidate = None
    for seeded in reversed(_seeded(PRE_SHIPMENT)):  # newest first; leaves the head to others
        current = await odoo_gateway.get_order(seeded["buyer_ref"], seeded["so_no"])
        if current.status != "CANCELLED":
            candidate = (seeded["buyer_ref"], seeded["so_no"], current)
            break
    assert candidate is not None, "every seeded pre-shipment order is already cancelled"
    buyer, so, before = candidate

    with pytest.raises(Conflict) as exc:
        await odoo_gateway.cancel_order(
            buyer,
            so,
            expected_version=_stale(before.version),
            reason_code="buyer_request",
            idempotency_key=idem_key(),
        )
    assert exc.value.details["current_version"] == before.version
    assert (await odoo_gateway.get_order(buyer, so)).status == before.status

    out = await odoo_gateway.cancel_order(
        buyer,
        so,
        expected_version=before.version,
        reason_code="buyer_request",
        idempotency_key=idem_key(),
    )

    assert out.status == "CANCELLED"
    assert (await odoo_gateway.get_order(buyer, so)).status == "CANCELLED"
    with pytest.raises(Conflict):  # the version moved on; replaying the old token is refused
        await odoo_gateway.cancel_order(
            buyer,
            so,
            expected_version=before.version,
            reason_code="buyer_request",
            idempotency_key=idem_key(),
        )
