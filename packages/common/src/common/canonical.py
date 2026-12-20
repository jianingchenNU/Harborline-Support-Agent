"""Canonical JSON-ready form of a payload, shared by every hash that two services compare.

The ERP idempotency ledger (`erp_gateway.idempotency`), commerce-mcp's payload hash and the
worker's proposed actions (`policy.actions.payload_hash`) must hash the same arguments to the
same bytes, so the canonical form lives here, once: models as their fields, datetimes as UTC
ISO 8601, dates as ISO 8601, Decimals as their exact string, mappings and sequences element by
element.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

from pydantic import BaseModel


def canonical(value: Any) -> Any:
    """JSON-ready canonical form: models as their fields, datetimes as UTC ISO 8601."""
    if isinstance(value, BaseModel):
        return canonical(value.model_dump(mode="python"))
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("naive datetime in an idempotent payload")
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Mapping):
        items = cast(Mapping[Any, Any], value)
        return {str(k): canonical(v) for k, v in items.items()}
    if isinstance(value, list | tuple):
        seq = cast(list[Any] | tuple[Any, ...], value)
        return [canonical(v) for v in seq]
    return value


__all__ = ["canonical"]
