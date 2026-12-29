"""No user text, previous shipment state or browser-provided reference can select an order."""

# ruff: noqa: PT009, PT027
from types import SimpleNamespace
from unittest import TestCase
from uuid import UUID

import manual_order as mo


def thread(ref="RO-1013"):
    so, buyer, contact = mo.ORDERS[ref]
    ticket = SimpleNamespace(id=UUID(int=40), contact_id="contact", buyer_id=buyer)
    message = SimpleNamespace(
        id=UUID(int=3),
        ticket_id=ticket.id,
        sender_verified=True,
        buyer_id=buyer,
        contact_id=ticket.contact_id,
        from_addr=contact,
    )
    rows = []
    for index in range(1, 4):
        human = index == 3
        key = str(index) * 40
        rows.append(
            dict(
                id=UUID(int=index),
                message_id=f"<live-{key}@harborline.example>",
                in_reply_to=None if not rows else rows[-1]["message_id"],
                subject=f"Live email demo | {ref} | {key[:8]}",
                trusted=True,
                human=human,
                intent=None if human else "order_status",
                draft=not human,
                checked=not human,
                sent=not human,
                facts_ok=True,
                tools=[]
                if human
                else [dict(id="tool:s0-c0", po=ref, so=so, order=True, tracking=False)],
            )
        )
    rows[1]["tools"].append(dict(id="tool:s0-c1", po=None, so=None, order=False, tracking=True))
    message.message_id = rows[-1]["message_id"]
    return rows, ticket, message


class ManualOrder(TestCase):
    def test_handoff_uses_only_identity_even_if_old_logistics_disagree(self):
        for ref, (so, _, _) in mo.ORDERS.items():
            rows, ticket, msg = thread(ref)
            rows[0]["tools"][0]["status"] = "SHIPPED"
            rows[1]["tools"][0]["status"] = "DELIVERED"
            self.assertEqual(mo._resolve(rows, ticket, msg), (ref, so))

    def test_no_tool_proof_does_not_use_the_subject_or_a_previous_text(self):
        rows, ticket, msg = thread()
        for row in rows:
            row.update(tools=[], body_text="Your sample order RO-1013 has shipped.")
        self.assertIsNone(mo._resolve(rows, ticket, msg))
        rows[-1]["in_reply_to"] = None
        self.assertIsNone(mo._resolve(rows[-1:], ticket, msg))

    def test_checked_held_reply_can_supply_an_id_but_not_its_claims(self):
        rows, ticket, msg = thread()
        rows[-1].update(
            draft=True, checked=True, human=False, intent="order_status", tools=rows[0]["tools"]
        )
        self.assertEqual(mo._resolve(rows, ticket, msg), ("RO-1013", "SO-2026-15047"))

    def test_untrusted_or_changed_sender_or_ticket(self):
        for change in (
            dict(sender_verified=False),
            dict(contact_id="other"),
            dict(buyer_id="B-17873"),
            dict(from_addr="other@example.org"),
            dict(ticket_id=UUID(int=9)),
            dict(id=UUID(int=1)),
            dict(message_id="<other@example.org>"),
        ):
            rows, ticket, msg = thread()
            vars(msg).update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                mo._resolve(rows, ticket, msg)

    def test_foreign_or_unsafe_turn_invalidates_the_whole_chain(self):
        for change in (
            dict(trusted=False),
            dict(checked=False),
            dict(facts_ok=False),
            dict(sent=False),
            dict(draft=False),
            dict(human=True),
            dict(intent="refund"),
            dict(in_reply_to=None),
            dict(message_id="<another@harborline.example>"),
            dict(subject="Live email demo | FI-1007 | 22222222"),
        ):
            rows, ticket, msg = thread()
            rows[1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                mo._resolve(rows, ticket, msg)

    def test_missing_ambiguous_or_conflicting_identity(self):
        for change in (
            dict(id="tool:s1-c0"),
            dict(po="FI-1007"),
            dict(so="SO-2026-14903"),
            dict(po=None),
            dict(so=None),
            dict(order=False),
            dict(tracking=True),
        ):
            rows, ticket, msg = thread()
            rows[1]["tools"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                mo._resolve(rows, ticket, msg)
        for which in (0, 1):
            rows, ticket, msg = thread()
            tools = rows[1]["tools"]
            tools.append(tools[which])
            with self.assertRaises(ValueError):
                mo._resolve(rows, ticket, msg)

    def test_incomplete_or_ambiguous_aggregate(self):
        rows, ticket, msg = thread()
        for bad in ([], rows[:-1], rows[1:], [rows[0], *rows], rows * 8):
            with self.assertRaises(ValueError):
                mo._resolve(bad, ticket, msg)
