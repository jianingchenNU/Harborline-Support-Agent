"""What the tools need: the ERP and logistics gateways (ports), the mcp store, the approval-token
verify keys, the policy registry, a clock (aware UTC), the auto-execution allowlist and the photo
evidence reader (default: counts 0, so a damage claim never passes on evidence without the
agent database).

Defaults keep read-only wiring short (`Deps(erp, logistics)`) and fail closed for writes: an
in-memory store and an EMPTY key set, so every approval token is refused until real keys are
configured; and an EMPTY auto-execution allowlist, so even an `auto_approve` verdict needs a token.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from commerce_mcp.evidence import NoPhotoEvidenceReader, PhotoEvidenceReader
from commerce_mcp.store import InMemoryMcpStore, McpStore
from commerce_mcp.tokens import KeySet
from erp_gateway.protocol import ErpGateway
from erp_gateway.tracking import LogisticsGateway
from policy import PolicyRegistry, default_registry


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Deps:
    erp: ErpGateway
    logistics: LogisticsGateway
    store: McpStore = field(default_factory=InMemoryMcpStore)
    keys: KeySet = field(default_factory=KeySet.empty)
    policies: PolicyRegistry = field(default_factory=default_registry)
    clock: Callable[[], datetime] = utc_now
    # Write tools that may run without an approval token on an `auto_approve` verdict
    # (McpSettings.mcp_auto_execute_actions; M2 gate G9). Validated by `build_server`.
    auto_execute: frozenset[str] = frozenset()
    # Photo evidence of the ticket (M3.8): view app.ticket_photo_evidence in production.
    evidence: PhotoEvidenceReader = field(default_factory=NoPhotoEvidenceReader)


__all__ = ["Deps", "utc_now"]
