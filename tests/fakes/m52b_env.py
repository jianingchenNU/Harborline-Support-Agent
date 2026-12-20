"""Test kit of M5.2 part 2b: an order the fake commerce-mcp reports in a chosen state, so a run
reaches a policy verdict without poking the FakeErpAdapter.

`arm_order(mcp, status=...)` makes the recording MCP answer `get_order`, `get_buyer_profile` and
`get_fx_rate` with typed results the test controls (the shapes of contracts/mcp-tools.md "Read
tools"); every other tool stays the real server over the FakeErpAdapter. Nothing here calls a
write tool: `RecordingMcp` raises `WriteToolReachedMcp` for one.

The order is `SO-2026-01842` (PO `NH-4471`, buyer `B-10421`): two lines in EUR whose value is
100 x 50.00 + 200 x 30.00 = 11,000.00 EUR (1,100,000 minor units).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fakes.sop_env import SO, ok_result

PO = "NH-4471"
VERSION = "7"
FX_RATE = "1.10"  # USD per EUR, as the get_fx_rate tool states it (an exact decimal string)
LINES: list[dict[str, Any]] = [
    {
        "sku": "P-100",
        "desc": "Oak side table",
        "qty": 100,
        "unit_price": {"amount_minor": 5000, "currency": "EUR"},
    },
    {
        "sku": "P-200",
        "desc": "Linen cushion cover",
        "qty": 200,
        "unit_price": {"amount_minor": 3000, "currency": "EUR"},
    },
]
LINES_VALUE_MINOR = 100 * 5000 + 200 * 3000  # 1,100,000


def order_body(status: str, *, version: str = VERSION, currency: str = "EUR") -> dict[str, Any]:
    lines = [{**line, "unit_price": {**line["unit_price"], "currency": currency}} for line in LINES]
    money = {"amount_minor": LINES_VALUE_MINOR, "currency": currency}
    return {
        "so_no": SO,
        "po_no": PO,
        "status": status,
        "incoterm": "FOB",
        "lines": lines,
        "totals": money,
        "paid": {"amount_minor": 330000, "currency": currency},
        "refunded": {"amount_minor": 0, "currency": currency},
        "version": version,
        "milestones": [],
    }


def profile_body(flags: Sequence[str] = (), currency: str = "EUR") -> dict[str, Any]:
    return {
        "buyer_id": "B-10421",
        "company": "Nordhavn Interiors ApS",
        "country": "DK",
        "currency": currency,
        "payment_terms": "30/70 T/T",
        "lc_capable": True,
        "default_incoterm": "FOB",
        "account_flags": list(flags),
    }


def arm_order(
    mcp: Any,
    *,
    status: str,
    flags: Sequence[str] = (),
    version: str = VERSION,
    currency: str = "EUR",
) -> None:
    """The MCP now says the order is `status` (version `version`), the buyer carries `flags`
    and one EUR is `FX_RATE` USD."""
    mcp.override["get_order"] = lambda _i, _a: ok_result(
        order_body(status, version=version, currency=currency)
    )
    mcp.override["get_buyer_profile"] = lambda _i, _a: ok_result(profile_body(flags, currency))
    mcp.override["get_fx_rate"] = lambda _i, _a: ok_result({"rate": FX_RATE, "as_of": "2026-12-20"})


__all__ = [
    "FX_RATE",
    "LINES",
    "LINES_VALUE_MINOR",
    "PO",
    "VERSION",
    "arm_order",
    "order_body",
    "profile_body",
]
