# Use unittest assertions so these tests run without pytest.
# ruff: noqa: PT009
"""Offline contract tests. No Gmail, model, server or ERP calls."""

import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import order_context as oc

PO = "RO-1013"
BUYER = "B-12931"
ASK = "Thanks! Do you have a confirmed arrival date for it?"
SUBJECT = "Shipping update for PO RO-1013"


def sample(tag, body, parent=None):
    return NS(
        id=UUID(int=int(tag, 16)),
        ticket_id=UUID(int=42),
        channel="email",
        direction="inbound",
        message_id=f"<live-{tag * 40}@harborline.example>",
        in_reply_to=parent,
        sender_verified=True,
        buyer_id=BUYER,
        from_addr="rita.porter@robinson-and-sons.example",
        subject=f"Live email demo | RO-1013 | {tag * 8}",
        body_text=body,
        classification={
            "primary": {"intent": "order_status", "confidence": 0.95},
            "secondary": [],
            "injection_suspected": False,
            "urgency": "normal",
            "entities": {"amounts": []},
        },
    )


def context():
    previous = sample("a", "Subject: " + SUBJECT + "\n\nHas it shipped?")
    current = sample("b", oc.normalize_followup(ASK, PO, BUYER), previous.message_id)
    ticket = NS(id=current.ticket_id, buyer_id=BUYER, flags=[], escalated_to=None)
    return current, previous, ticket


class Followup(unittest.TestCase):
    def test_no_rewriting_the_question(self):
        normalized = oc.normalize_followup(ASK, PO, BUYER)
        self.assertTrue(normalized.endswith(ASK))
        self.assertEqual(normalized.count(PO), 1)
        self.assertNotIn("SO-", normalized)
        self.assertEqual(oc.normalize_followup(normalized, PO, BUYER), normalized)
        self.assertEqual(
            oc.normalize_followup("Is RO-1013 shipped?", PO, BUYER), "Is RO-1013 shipped?"
        )
        self.assertIn("FI-1007", oc.normalize_followup("What next?", "FI-1007", "B-17873"))

    def test_never_inherit_an_unrelated_order(self):
        for question in (
            "Is FI-1007 shipped?",
            "RO-1013 and FI-1007",
            "PO [number]",
            "another order",
            "new PO",
            "SO-2026-15047",
            "RO-10130",
            "",
        ):
            with self.subTest(question=question):
                self.assertIsNone(oc.normalize_followup(question, PO, BUYER))
        self.assertIsNone(oc.normalize_followup(ASK, PO, "B-17873"))
        self.assertIsNone(oc.normalize_followup(ASK, "XX", BUYER))

    def test_arrival_requested(self):
        for question in (
            ASK,
            "When might it arrive?",
            "ETA?",
            "Delivery date?",
            "When can we expect it?",
            "什么时候到货\uff1f",
        ):
            self.assertTrue(oc.arrival_question(question), question)
        for question in ("Has it shipped?", "When did it depart?", "Was this by sea?"):
            self.assertFalse(oc.arrival_question(question), question)

    def test_uncertainty_must_be_supported(self):
        for draft in (
            "Your order RO-1013 has shipped. "
            "The planned arrival on 15 December 2026 is not yet confirmed.",
            "The current plan shows arrival at Felixstowe on 15 December 2026, "
            "but this is a planned date and may change.",
            "The arrival date has not yet been confirmed.",
            "There is no confirmed delivery date yet.",
            "We do not have a firm arrival date.",
            "The ETA is an estimate only.",
            "I cannot confirm the arrival date yet.",
        ):
            self.assertTrue(oc.unconfirmed_arrival(draft), draft)

    def test_no_unsupported_or_conflicting_summary(self):
        for draft in (
            "The arrival date is confirmed.",
            "The arrival date was 15 December.",
            "Could you send the order number for an estimated arrival date?",
            "We could not match the order. No confirmed arrival date yet.",
            "Arrival was initially planned. It arrived yesterday.",
            "Estimated arrival tomorrow. Delivery has since been confirmed.",
            "Estimated arrival tomorrow. The order was delivered.",
            "This is the final delivery date. The earlier estimate was wrong.",
            "The arrival date is not an estimate.",
            "The shipment has an estimated weight. Arrival is tomorrow.",
            "There is no firm departure date. Arrival is tomorrow.",
            "The planned departure was yesterday. Arrival date is fixed.",
            "We are still waiting for an order number.",
            "Your order has shipped.",
            "The ETA is tentative but we promise it will arrive this week.",
        ):
            self.assertFalse(oc.unconfirmed_arrival(draft), draft)

    def test_scope(self):
        current, previous, ticket = context()
        self.assertEqual(oc._scope(current, previous, ticket, BUYER), PO)
        self.assertEqual(oc._scope(previous, None, ticket, BUYER), PO)
        for row, changes in (
            (
                current,
                dict(
                    ticket_id=UUID(int=9),
                    direction="outbound",
                    subject="Live email demo | RO-1013 | aaaaaaaa",
                    message_id="<ordinary@example.org>",
                    sender_verified=False,
                    from_addr="guest@example.org",
                    buyer_id="B-17873",
                    body_text="FI-1007",
                    in_reply_to="<forged>",
                    classification={},
                ),
            ),
            (
                previous,
                dict(
                    ticket_id=UUID(int=9),
                    sender_verified=False,
                    from_addr="guest@example.org",
                    buyer_id="B-17873",
                    body_text="FI-1007",
                ),
            ),
            (ticket, dict(flags=["hold"], escalated_to="review", buyer_id="other")),
        ):
            for field, other in changes.items():
                with self.subTest(field=field, value=other):
                    before = getattr(row, field)
                    setattr(row, field, other)
                    self.assertIsNone(oc._scope(current, previous, ticket, BUYER))
                    setattr(row, field, before)
        self.assertIsNone(oc._scope(current, None, ticket, BUYER))
        self.assertIsNone(oc._scope(current, previous, ticket, "B-17873"))

    def test_demo_buyer_mapping_matches_release(self):
        # Public sample IDs from the pinned synthetic release. Leave the actual
        # order database and the other customers out of this source snapshot.
        pairs = {"FI-1007": ("B-17873", "SO-2026-14903"), "RO-1013": ("B-12931", "SO-2026-15047")}
        self.assertEqual(set(oc.SAMPLES), set(pairs))
        for po, (buyer, so) in pairs.items():
            self.assertEqual(oc.SAMPLES[po][0], buyer)
            self.assertNotIn(so, Path(oc.__file__).read_text("utf8"))


class Gather(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        current, previous, ticket = context()
        self.message = current
        self.state = dict(
            ticket_id=str(ticket.id),
            message_id=str(current.id),
            sender={"verified": True, "buyer_id": BUYER},
            path=["sop_start"],
            intent="order_status",
            ordinal=0,
            sop_id="SOP-ORD-01",
            sop_version="2026.12.1",
            budget={},
        )

        async def scope(ctx, state, buyer):
            return oc._scope(current, previous, ticket, buyer), current.body_text

        self.original = AsyncMock(return_value="original")
        self.saved = AsyncMock(side_effect=lambda ctx, name, update, **kw: update)
        self.budget = Mock()
        self.budget.from_dict.return_value.allows_call.return_value = True
        self.gather = NS(
            sop_gather=self.original,
            run_context=lambda config: NS(deps=NS(mcp_tool_schemas={}, mcp_call_tool=object())),
            NAME="sop_gather",
            offered_tools=Mock(return_value=["get_order", "get_shipment_tracking"]),
            seq_of=lambda state, turn: turn,
            Budget=self.budget,
            record_update=self.saved,
            run_identity_from_state=lambda s: NS(
                sender_verified=s["sender"]["verified"], acting_buyer_id=s["sender"]["buyer_id"]
            ),
        )
        self.hook = oc._wrap(self.gather, NS(version="2026.12.1"), scope)

    async def test_fresh_lookups_order_then_tracking(self):
        first = await self.hook(self.state, {})
        self.assertEqual(
            first["pending"],
            dict(kind="call", id="sop0_turn0", name="get_order", arguments={"ref": PO}),
        )
        self.assertEqual(self.saved.call_args.kwargs["seq"], 0)
        self.state.update(
            first,
            pending=None,
            calls=[{"name": "get_order", "outcome": "ok"}],
            facts={"order": {"so_no": "SO-2026-55555", "po_no": PO, "status": "SHIPPED"}},
        )
        second = await self.hook(self.state, {})
        self.assertEqual(
            second["pending"],
            dict(
                kind="call",
                id="sop0_turn1",
                name="get_shipment_tracking",
                arguments={"so_no": "SO-2026-55555"},
            ),
        )
        self.assertEqual(self.saved.call_args.kwargs["seq"], 1)
        self.state.update(second, pending=None)
        self.state["calls"].append({"name": "get_shipment_tracking", "outcome": "ok"})
        self.assertEqual((await self.hook(self.state, {}))["pending"]["kind"], "finish")
        self.original.assert_not_called()

    async def test_no_tracking_on_unrelated_or_missing_lookup(self):
        self.state.update(turns=1, calls=[{"name": "get_order", "outcome": "ok"}])
        for fact in (
            {},
            {"po_no": "FI-1007", "so_no": "SO-2026-11555"},
            {"po_no": PO, "so_no": "SO-XXX"},
            {"po_no": PO, "so_no": "SO-2026-11555", "status": "CANCELLED"},
        ):
            self.state["facts"] = {"order": fact}
            out = await self.hook(self.state, {})
            self.assertTrue(out == "original" or out["pending"]["kind"] == "finish")

    async def test_other_procedures_unaffected(self):
        for change in (
            dict(sop_id="SOP-ORD-03"),
            dict(ordinal=1),
            dict(intent="refund"),
            dict(sender={"verified": False, "buyer_id": BUYER}),
            dict(sender={"verified": True, "buyer_id": "B-17873"}),
        ):
            self.assertEqual(await self.hook({**self.state, **change}, {}), "original")
        self.saved.assert_not_called()

    async def test_cannot_expand_tools_or_budget(self):
        self.gather.offered_tools.return_value = []
        self.assertEqual(await self.hook(self.state, {}), "original")
        self.gather.offered_tools.return_value = ["get_order"]
        self.budget.from_dict.return_value.allows_call.return_value = False
        out = await self.hook(self.state, {})
        self.assertEqual(out["review_reason"], "step_budget_exceeded")


if __name__ == "__main__":
    unittest.main()
