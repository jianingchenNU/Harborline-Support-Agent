"""Payload hash for the ERP idempotency ledger (contracts/erp-integration.md §11).

A repeated `idempotency_key` with the same hash is a retry (the stored result is returned); with
a different hash it is a reuse (`ValidationError(idempotency_key_reuse)`). The hash is
`sha256` over the canonical JSON of `{operation, buyer_id, args}` (sorted keys, compact
separators). `expected_version` and `idempotency_key` are never part of it: a retry carries the
original, possibly stale, version and must still match.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

from pydantic import BaseModel

EXCLUDED_ARGS: frozenset[str] = frozenset({"expected_version", "idempotency_key"})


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


def payload_hash(operation: str, buyer_id: str, args: Mapping[str, Any]) -> str:
    envelope = {
        "operation": operation,
        "buyer_id": buyer_id,
        "args": {k: canonical(v) for k, v in args.items() if k not in EXCLUDED_ARGS},
    }
    text = json.dumps(envelope, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


__all__ = ["EXCLUDED_ARGS", "canonical", "payload_hash"]
