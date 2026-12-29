"""Offline worker reads. Only the MCP boundary and its run dependencies are fakes."""

# ruff: noqa: PT009, PT027
import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, call, patch
from uuid import UUID

import manual_erp
from test_order_facts import evidence

PO, SO, BUYER = "RO-1013", "SO-2026-15047", "B-12931"
READS = frozenset({"get_order", "get_shipment_tracking"})


def identity(buyer=BUYER, *, verified=True):
    return NS(
        ticket_id=str(UUID(int=1)),
        message_id=str(UUID(int=2)),
        sender_verified=verified,
        acting_buyer_id=buyer,
    )


def result(data, outcome="ok"):
    return NS(content=data, outcome=outcome)


def wire(status="SHIPPED", *, fisher=False):
    data = evidence(status=status, fisher=fisher)
    order = data["order"]
    del order["matched"], order["versioned"]
    order.update(
        so_no="SO-2026-14903" if fisher else SO,
        version="version-from-erp",
        paid={"minor": 101},
        consignee="Private",
        lines=[{"desc": "Untrusted text"}],
    )
    data["tracking"].update(bl_no="Internal", container_nos=["Private"])
    return order, data["tracking"]


class ManualERP(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.deps, self.scoped = object(), object()
        self.identity = identity()
        self.resolve = AsyncMock(return_value=self.scoped)
        self.execute = AsyncMock()
        self.enterContext(
            patch.dict(
                "sys.modules",
                {
                    "agent.pipeline": NS(deps_of_run=self.resolve),
                    "agent.sop.call_tool": NS(execute=self.execute, OK="ok"),
                    "agent.tools.mcp_caller": NS(RunIdentity=NS),
                },
            )
        )

    async def refresh(self, po=PO, so=SO):
        return await manual_erp.refresh(self.deps, self.identity, po, so)

    async def test_only_two_buyer_scoped_reads_and_minimal_output(self):
        self.execute.side_effect = list(map(result, wire()))
        self.assertEqual(
            await self.refresh(),
            dict(
                po_no=PO,
                status="SHIPPED",
                has_shipped=True,
                arrival_at_destination_port_confirmed=False,
                delivered=False,
                arrival_date_is_estimate_only=True,
                firm_arrival_date_confirmed=False,
            ),
        )
        self.resolve.assert_awaited_once_with(self.deps)
        self.assertEqual(
            self.execute.await_args_list,
            [
                call(
                    self.scoped, self.identity, READS, dict(name="get_order", arguments={"ref": PO})
                ),
                call(
                    self.scoped,
                    self.identity,
                    READS,
                    dict(name="get_shipment_tracking", arguments={"so_no": SO}),
                ),
            ],
        )

    async def test_rechecks_every_time_including_after_erp_changes_or_goes_down(self):
        self.execute.side_effect = [
            *map(result, wire()),
            *map(result, wire("ARRIVED")),
            result(None, "error"),
        ]
        self.assertEqual((await self.refresh())["status"], "SHIPPED")
        arrived = await self.refresh()
        self.assertEqual(arrived["status"], "ARRIVED")
        self.assertTrue(arrived["arrival_at_destination_port_confirmed"])
        self.assertFalse(arrived["delivered"])
        self.assertIsNone(await self.refresh())
        self.assertEqual(self.execute.await_count, 5)

    async def test_other_sample_and_actual_delivery(self):
        self.identity = identity("B-17873")
        self.execute.side_effect = list(map(result, wire("DELIVERED", fisher=True)))
        data = await self.refresh("FI-1007", "SO-2026-14903")
        self.assertEqual(data["po_no"], "FI-1007")
        self.assertTrue(data["delivered"])
        self.assertTrue(data["firm_arrival_date_confirmed"])
        self.assertFalse(data["arrival_date_is_estimate_only"])

    async def test_unverified_or_unbound_identity_cannot_read(self):
        self.identity.message_id = self.identity.ticket_id
        self.assertIsNone(await self.refresh())
        for bad in (identity("B-17873"), identity("", verified=False), identity(verified=1), None):
            self.identity = bad
            self.assertIsNone(await self.refresh())
        self.identity = identity()
        for po, so in ((PO, "SO-2026-14903"), ("FI-1007", SO), ("UNKNOWN", SO), ([], SO)):
            self.assertIsNone(await self.refresh(po, so))
        self.resolve.assert_not_awaited()
        self.execute.assert_not_awaited()

    async def test_hung_tool_cannot_exhaust_the_reply_check_window(self):
        async def pending(*args):
            await asyncio.Event().wait()

        self.execute.side_effect = pending
        with patch.object(manual_erp, "_TIMEOUT_S", 0):
            self.assertIsNone(await self.refresh())
        self.execute.assert_awaited_once()

    async def test_bad_order_never_authorizes_tracking(self):
        for change in (
            dict(po_no="FI-1007"),
            dict(so_no="SO-2026-14903"),
            dict(version=" "),
            dict(version=None),
            dict(status="CANCELLED"),
            dict(buyer_id="B-17873"),
            dict(milestones=[]),
        ):
            with self.subTest(change=change):
                order, tracking = wire()
                self.execute.reset_mock()
                self.execute.side_effect = [result(order | change), result(tracking)]
                self.assertIsNone(await self.refresh())
                self.execute.assert_awaited_once()

    async def test_missing_or_conflicting_tracking_is_not_evidence(self):
        order, tracking = wire()
        for bad in (
            None,
            [],
            {},
            tracking | dict(status="ARRIVED"),
            tracking | dict(eta="2026-12-16"),
            tracking | dict(events=[]),
            tracking | dict(so_no="SO-2026-14903"),
            tracking | dict(buyer_id="B-17873"),
        ):
            self.execute.side_effect = [result(order), result(bad)]
            self.assertIsNone(await self.refresh())

    async def test_errors_do_not_supply_facts_even_with_payload(self):
        order, tracking = wire()
        for responses in (
            [result(order, "refused")],
            [result(order), result(tracking, "error")],
            [result(order), TimeoutError()],
        ):
            self.execute.side_effect = responses
            self.assertIsNone(await self.refresh())
        self.resolve.side_effect = TimeoutError()
        self.assertIsNone(await self.refresh())
        self.resolve.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.refresh()
