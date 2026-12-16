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


def booking_args(so_no: str, amount: Any, reason: str, claim_id: str | None) -> dict[str, Any]:
    """Hashed arguments of create_credit_note / create_refund. `claim_id` only when set, so the
    hash of a booking without a claim is unchanged (M2 gate G1)."""
    args: dict[str, Any] = {"so_no": so_no, "amount": amount, "reason": reason}
    if claim_id is not None:
        args["claim_id"] = claim_id
    return args


def cancel_args(so_no: str, reason_code: str, fee: Any) -> dict[str, Any]:
    """Hashed arguments of cancel_order. `fee` (a Money) only when it is not zero: no fee and a
    zero fee are the same request (M2 gate G7)."""
    args: dict[str, Any] = {"so_no": so_no, "reason_code": reason_code}
    if fee is not None and fee.amount_minor != 0:
        args["fee"] = fee
    return args


__all__ = ["EXCLUDED_ARGS", "booking_args", "cancel_args", "canonical", "payload_hash"]
