"""Fresh, read-only ERP evidence for one manual reply in the interactive worker.

The caller supplies the verified inbound identity and the thread's validated PO/SO
pair. No previous shipment state, draft text or model argument enters these reads.
"""

from __future__ import annotations

import asyncio

import order_context
from manual_order import ORDERS

_READS = frozenset({"get_order", "get_shipment_tracking"})
_TIMEOUT_S = 6  # Include schema discovery and leave time for the guard within the API's 25s.


def _matches(data, po_no, so_no, buyer):
    # The tracking response normally omits the IDs and is scoped by its request.
    # Never accept a contradictory ID even if a future tool includes it.
    return (
        isinstance(data, dict)
        and data.get("po_no", po_no) == po_no
        and data.get("so_no", so_no) == so_no
        and data.get("buyer_id", buyer) == buyer
    )


async def refresh(deps, identity, po_no, so_no) -> dict | None:
    """Fetch both records as the current buyer. Any failed or ambiguous read supplies no fact."""
    from agent.pipeline import deps_of_run
    from agent.sop.call_tool import OK, execute
    from agent.tools.mcp_caller import RunIdentity

    if (
        not isinstance(identity, RunIdentity)
        or identity.sender_verified is not True
        or not identity.ticket_id
        or not identity.message_id
        or identity.ticket_id == identity.message_id
        or not isinstance(so_no, str)
        or not isinstance(po_no, str)
        or po_no not in ORDERS
        or ORDERS[po_no][:2] != (so_no, identity.acting_buyer_id)
    ):
        return None
    buyer = identity.acting_buyer_id
    try:
        async with asyncio.timeout(_TIMEOUT_S):
            scoped = await deps_of_run(deps)
            order_result = await execute(
                scoped, identity, _READS, {"name": "get_order", "arguments": {"ref": po_no}}
            )
            order = order_result.content
            if (
                order_result.outcome != OK
                or not _matches(order, po_no, so_no, buyer)
                or order.get("po_no") != po_no
                or order.get("so_no") != so_no
                or not isinstance(order.get("version"), str)
                or not order["version"].strip()
                or order.get("status") not in ("SHIPPED", "ARRIVED", "DELIVERED")
                or order_context._shipment_evidence(order, None, arrival=True)
            ):
                return None
            tracked = await execute(
                scoped,
                identity,
                _READS,
                {"name": "get_shipment_tracking", "arguments": {"so_no": so_no}},
            )
            if (
                tracked.outcome != OK
                or not _matches(tracked.content, po_no, so_no, buyer)
                or order_context._shipment_evidence(order, tracked.content, arrival=True)
            ):
                return None
    except Exception:
        # The caller treats absence of evidence as a failed check. No raw tool
        # result (including exceptions with private fields) is logged here.
        return None

    # Only actual events prove dispatch and arrival. A forecast is never a promise.
    # Deliberately withhold dates, names, amounts and internal order / shipment IDs.
    status = order["status"]
    arrived = status in ("ARRIVED", "DELIVERED")
    return {
        "po_no": po_no,
        "status": status,
        "has_shipped": True,
        "arrival_at_destination_port_confirmed": arrived,
        "delivered": status == "DELIVERED",
        "arrival_date_is_estimate_only": not arrived,
        "firm_arrival_date_confirmed": arrived,
    }
