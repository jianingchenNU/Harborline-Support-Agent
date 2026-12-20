"""The buyer's auto-approved total of the last 30 days (M6.1c; owner decision 3, 2026-12-20).

One computation for both users: the auto band's own cap check of the money writes
(`writes._auto_approved_30d`) and the read tool `get_auto_approved_total`, which the worker calls
by code to fill `auto_approved_last_30d` (never offered to a model). The amounts come from the
store's records of automatically executed money actions (`McpStore.auto_approved_total`); an
amount in another currency is converted at the ERP's rate of the day.
"""

from __future__ import annotations

from datetime import timedelta

from commerce_mcp.deps import Deps
from common.money import Money, convert

AUTO_WINDOW = timedelta(days=30)


async def auto_approved_total(deps: Deps, buyer: str, currency: str) -> Money:
    """Sum of the buyer's auto-approved money actions since `now - 30 days`, in `currency`."""
    total = Money.zero(currency)
    for m in await deps.store.auto_approved_total(buyer, deps.clock() - AUTO_WINDOW):
        if m.currency == currency:
            total = total + m
        else:
            rate = (await deps.erp.get_fx_rate(m.currency, currency)).rate
            total = total + convert(m, rate, currency)
    return total


__all__ = ["AUTO_WINDOW", "auto_approved_total"]
