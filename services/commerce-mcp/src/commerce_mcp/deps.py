"""What the tools need: the ERP gateway and the logistics gateway (both ports)."""

from __future__ import annotations

from dataclasses import dataclass

from erp_gateway.protocol import ErpGateway
from erp_gateway.tracking import LogisticsGateway


@dataclass(frozen=True, slots=True)
class Deps:
    erp: ErpGateway
    logistics: LogisticsGateway


__all__ = ["Deps"]
