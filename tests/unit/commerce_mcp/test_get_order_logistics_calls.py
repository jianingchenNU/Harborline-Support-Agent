"""M5.2a verification finding 1: one `get_order` asks logistics for events at most once.

Today the FakeErpAdapter derives the status from `list_events(bl)` and the tool then calls
`list_events(bl)` again for the milestones, so two DCSA requests per call (each 8 s on the
seeded logistics-mock)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from mcp import Client

from erp_gateway.fake import FakeErpAdapter
from erp_gateway.tracking import FakeLogisticsGateway
from fakes.erp_backends import copy_fixture_dir

SO = "SO-2026-01842"  # has a B/L and events in the fixture


class CountingLogistics:
    def __init__(self, inner: FakeLogisticsGateway) -> None:
        self._inner = inner
        self.event_calls: list[str] = []
        self.shipment_calls: list[str] = []

    async def get_shipment(self, bl_no: str) -> Any:
        self.shipment_calls.append(bl_no)
        return await self._inner.get_shipment(bl_no)

    async def list_events(self, bl_no: str) -> Any:
        self.event_calls.append(bl_no)
        return await self._inner.list_events(bl_no)


async def test_get_order_makes_one_events_request(tmp_path: Path) -> None:
    seed = copy_fixture_dir(tmp_path / "erp")
    logistics = CountingLogistics(FakeLogisticsGateway.from_seed_dir(seed))
    erp = FakeErpAdapter.from_seed_dir(seed, logistics)  # pyright: ignore[reportArgumentType]
    server_mod = importlib.import_module("commerce_mcp.server")
    server = server_mod.build_server(server_mod.Deps(erp=erp, logistics=logistics))
    async with Client(server, raise_exceptions=True) as client:
        result = await client.call_tool(
            "get_order", {"ref": SO}, meta={"acting_buyer_id": "B-10421"}
        )
    assert not result.is_error
    out = result.structured_content
    assert out is not None
    assert [m["code"] for m in out["milestones"]] == ["LOAD", "DEPA"]  # still has milestones
    assert out["status"]  # and still a derived status
    assert len(logistics.event_calls) <= 1, logistics.event_calls
