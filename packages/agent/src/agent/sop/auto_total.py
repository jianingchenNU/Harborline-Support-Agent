"""The buyer's auto-approved total of the last 30 days, read by CODE (M6.1c).

Owner ruling 2026-12-20: "`auto_approved_last_30d` ... computed by code from the system's own
records of automatically executed money actions for the buyer in the last 30 days, never from a
model and never from the message. Until then it stays fail-closed." Owner decision 3:
"get_auto_approved_total as a read-only commerce-mcp tool, called by code and never offered to a
model: accepted."

`read_auto_approved_total(deps, state, currency)`: one code-built read `get_auto_approved_total
{"currency": currency}` through `McpToolCaller` (`agent.sop.code_reads.read_tool`: the acting
buyer's `_meta`, the gather loop's timeout). It returns the total as `Money` only for the exact
answer `{"total": {"amount_minor": int >= 0, "currency": <currency>}, "window_days": 30}`, and
None (never raises) for everything else: no verified acting buyer (no call at all), a tool the
server does not list (no call), a typed error, an exception or timeout, any other shape. None
keeps the fail-closed total of `agent.sop.facts`. The caller renews the lease first and holds no
transaction open.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from agent.deps import GraphDeps
from agent.sop.code_reads import CodeReadFailed, read_tool
from agent.tools.mcp_caller import run_identity_from_state
from common.money import Money

TOOL = "get_auto_approved_total"
WINDOW_DAYS = 30


def _total_of(content: object, currency: str) -> Money | None:
    if not isinstance(content, Mapping):
        return None
    body = cast(Mapping[str, Any], content)
    window = body.get("window_days")
    if type(window) is not int or window != WINDOW_DAYS:
        return None
    total = body.get("total")
    if not isinstance(total, Mapping):
        return None
    fields = cast(Mapping[str, Any], total)
    amount, got_currency = fields.get("amount_minor"), fields.get("currency")
    if type(amount) is not int or amount < 0 or got_currency != currency:
        return None
    try:
        return Money(amount_minor=amount, currency=currency)
    except ValueError:
        return None


async def read_auto_approved_total(
    deps: GraphDeps, state: Mapping[str, Any], currency: str
) -> Money | None:
    """The buyer's auto-approved 30-day total in `currency`, or None (see the module doc)."""
    if not run_identity_from_state(state).sender_verified:
        return None
    if deps.mcp_call_tool is None or TOOL not in (deps.mcp_tool_schemas or {}):
        return None
    try:
        content = await read_tool(deps, state, TOOL, {"currency": currency})
    except CodeReadFailed:
        return None
    except Exception:  # never raises: any failure keeps the fail-closed total
        return None
    return _total_of(content, currency)


__all__ = ["TOOL", "WINDOW_DAYS", "read_auto_approved_total"]
