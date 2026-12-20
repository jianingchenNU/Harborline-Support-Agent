"""The write tools' risk tiers and payload hash, shared by commerce-mcp and the worker.

commerce-mcp (`commerce_mcp.writes`, which re-exports these names) checks an approval token's
`ph` claim and its idempotency rows against `payload_hash`; the worker fixes the same hash and
tier on each `ProposedAction` when it proposes the action (contracts/agent-state.md). They live
here so the agent never imports the tool server (AGENTS.md: only commerce-mcp reaches the ERP
gateway) and both sides compute the same bytes. Values unchanged from M2/M3.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, Literal

from common.canonical import canonical

Tier = Literal["R1", "R2", "R3"]

# R2 tools without a policy (create_rma, update_contact) always need a supervisor's approval.
DEFAULT_APPROVERS: frozenset[str] = frozenset({"supervisor"})
TIERS: dict[str, Tier] = {
    "send_document": "R1",
    "create_claim": "R1",
    "request_order_change": "R2",
    "cancel_order": "R2",
    "create_rma": "R2",
    "update_contact": "R2",
    "issue_credit_note": "R3",
    "issue_refund": "R3",
}
# Arguments that never enter the payload hash: a retry may carry a stale version or a new token.
HASH_EXCLUDED = frozenset({"expected_version", "idempotency_key", "approval_token"})


def payload_hash(tool: str, buyer: str, args: Mapping[str, Any]) -> str:
    """sha256 over canonical JSON of {tool, buyer, args}; version/key/token excluded.

    Public contract (contracts/agent-state.md): the idempotency payload hash AND the approval
    token's `ph` claim. `args` are the tool's declared arguments except `HASH_EXCLUDED`, absent
    optional ones as None; a nested model (e.g. update_contact's `fields`) carries all of its
    fields."""
    envelope = {
        "tool": tool,
        "buyer_id": buyer,
        "args": {k: canonical(v) for k, v in args.items() if k not in HASH_EXCLUDED},
    }
    text = json.dumps(envelope, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


__all__ = ["DEFAULT_APPROVERS", "HASH_EXCLUDED", "TIERS", "Tier", "payload_hash"]
