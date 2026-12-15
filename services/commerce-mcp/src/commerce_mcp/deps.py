"""What the tools need: the ERP and logistics gateways (ports), the mcp store, the approval-token
verify keys, the policy registry and a clock (aware UTC).

Defaults keep read-only wiring short (`Deps(erp, logistics)`) and fail closed for writes: an
in-memory store and an EMPTY key set, so every approval token is refused until real keys are
configured."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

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


__all__ = ["Deps", "utc_now"]
