"""Idempotency keys of proposed actions (contracts/agent-state.md `ProposedAction`).

"Idempotency keys are derived deterministically from ticket and action" (M5.1 carry-over): the
worker fixes the key when it proposes the action, so a run resumed after a crash proposes the
same key and commerce-mcp's ledger answers a repeated write once. The five parts are encoded
as one JSON array (unambiguous across field boundaries) and hashed with SHA-256: 64 hex
characters, within the tool's 1-200 character bound.
"""

from __future__ import annotations

import hashlib
import json

_DOMAIN = "harborline.sop.idempotency.v1"


def idempotency_key(
    *,
    ticket_id: str,
    message_id: str,
    subtask_ordinal: int,
    action_type: str,
    entity_id: str,
    round: int = 0,
) -> str:
    """Round 0 is the M5a key, byte for byte (the key is fixed at proposal and kept through
    approval, edits and retries of that round); a later round r >= 1 of the same message run
    appends r, so a definitive failure of round r never makes round r + 1 a key reuse."""
    parts: list[object] = [
        _DOMAIN,
        str(ticket_id),
        str(message_id),
        int(subtask_ordinal),
        action_type,
        entity_id,
    ]
    if int(round) != 0:
        parts.append(int(round))
    encoded = json.dumps(parts, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


__all__ = ["idempotency_key"]
