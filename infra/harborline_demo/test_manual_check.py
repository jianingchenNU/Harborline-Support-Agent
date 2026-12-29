# ruff: noqa: PT009, PT027
"""The demo worker can refresh records, never clear a guard finding or authorize a send."""

import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from uuid import UUID

import manual_check as mc

T, M = UUID(int=1), UUID(int=2)
PO = ("RO-1013", "SO-2026-15047")
ORDER = {"po_no": PO[0], "status": "SHIPPED", "firm_arrival_date_confirmed": False}
TARGET = mc.Target(M, "B-12931", "staff", 12, PO)


class ManualCheck(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ctx = NS(session_factory=object())
        self.guard = AsyncMock(return_value=[])
        self.get = self.enterContext(patch.object(mc, "target", AsyncMock(return_value=TARGET)))
        self.lookup = self.enterContext(
            patch.object(
                mc, "lookup", AsyncMock(return_value=NS(id="tool:shipment", content=ORDER))
            )
        )
        self.kb = NS(id="kb:general", content="Policy only.")
        self.facts = [
            self.kb,
            NS(id="tool:old", content={"status": "DELIVERED"}),
            NS(id="derived:arrival", content="old date"),
            NS(id="not_found:order", content=PO[0]),
        ]

    async def run_check(self):
        # Existing job protocol puts the ticket id in the message_id slot.
        return await mc.scoped(self.ctx, self.guard)(
            "状态已更新", ticket_id=T, message_id=T, facts=self.facts
        )

    async def test_refresh_replaces_stale_facts_and_preserves_guard_finding(self):
        warning = [{"check": "unsupported_claim", "detail": "Delivery is not confirmed."}]
        self.guard.return_value = warning
        self.assertEqual(await self.run_check(), warning)
        self.lookup.assert_awaited_once_with(self.ctx, T, TARGET)
        args = self.guard.await_args.kwargs
        self.assertEqual(args["message_id"], M)
        self.assertEqual([f.content for f in args["facts"]], [self.kb.content, ORDER])
        self.assertEqual(self.get.await_count, 2)

    async def test_no_previous_order_has_no_shipping_evidence(self):
        self.get.return_value = TARGET._replace(order=None)
        self.assertEqual(await self.run_check(), [])
        self.lookup.assert_not_awaited()
        self.assertEqual(self.guard.await_args.kwargs["facts"], [self.kb])

    async def test_ordinary_tickets_unchanged(self):
        self.get.return_value = None
        self.assertEqual(await self.run_check(), [])
        self.lookup.assert_not_awaited()
        self.assertIs(self.guard.await_args.kwargs["facts"], self.facts)

    async def test_failed_lookup_and_ambiguous_chain_stop_before_model(self):
        self.lookup.return_value = None
        self.assertEqual((await self.run_check())[0]["check"], "unsupported_claim")
        self.get.side_effect = ValueError("never disclose internal data")
        finding = (await self.run_check())[0]
        self.assertNotIn("internal data", finding["detail"])
        self.guard.assert_not_awaited()

    async def test_concurrent_change_invalidates_positive_result(self):
        for changed in (None, TARGET._replace(message_id=T), TARGET._replace(owner="new")):
            self.get.side_effect = [TARGET, changed]
            self.assertTrue(await self.run_check())

    async def test_requested_draft_uses_same_fresh_evidence_and_current_sender(self):
        original = AsyncMock()
        identity = NS(
            ticket_id=str(T), message_id=str(M), acting_buyer_id=TARGET.buyer, sender_verified=True
        )
        asked = NS(identity=identity)
        orders = mc.draft_orders(original)
        self.assertEqual(await orders(self.ctx, asked), [self.lookup.return_value])
        identity.message_id = str(T)
        with self.assertRaises(ValueError):
            await orders(self.ctx, asked)
        original.assert_not_awaited()
        self.lookup.assert_awaited_once()
