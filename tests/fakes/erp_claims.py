"""Set the state of a claim on either ERP backend (test-only; M2 gate round 2, R1).

Staff resolve or reject claims in the ERP; no gateway method does, so the tests reach in:
`FakeErpAdapter` through its order store (`_orders[so].claims`), Odoo through a JSON-2 `write`
on `harborline.claim` by the integration user. Needs no production hook."""

from __future__ import annotations

from typing import Any


async def set_claim_state(gateway: Any, so_no: str, claim_id: str, state: str) -> None:
    orders: dict[str, Any] | None = getattr(gateway, "_orders", None)
    if orders is not None:  # FakeErpAdapter
        order = orders[so_no]
        assert any(c.claim_id == claim_id for c in order.claims), claim_id
        order.claims = [
            c.model_copy(update={"status": state}) if c.claim_id == claim_id else c
            for c in order.claims
        ]
        return
    client: Any = getattr(gateway, "_c")  # noqa: B009  OdooAdapter's Json2Client
    rows = await client.call(
        "harborline.claim", "search_read", domain=[["name", "=", claim_id]], fields=["id"]
    )
    assert len(rows) == 1, f"claim {claim_id} not found in Odoo"
    await client.call("harborline.claim", "write", ids=[int(rows[0]["id"])], vals={"state": state})
