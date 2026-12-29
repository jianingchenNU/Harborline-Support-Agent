# Use unittest assertions so these tests run without pytest.
# ruff: noqa: PT009
"""Offline mail-context tests. Run with python -m unittest test_context.

Tests named test_gap_* characterize known defects in this snapshot. Replace
their assertions with the desired behavior when fixing the corresponding gap.
"""

from email.message import EmailMessage
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import mail_service as app

io, pair, bridge = app.mailio, app.pair, app.b
WORKSPACE = "b" * 48
SHIPPED = "Your sample order RO-1013 has shipped."
ASK = "When might it arrive?"


class MailContext(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app.old, "DATA", root))
        self.enterContext(patch.multiple(bridge, DB=root / "bridge.db", ACTIVE=root / "enabled"))
        self.enterContext(patch.object(pair, "DB", root / "exchange.db"))
        self.enterContext(patch.object(app, "PENDING", {}))
        self.enterContext(patch.object(app.beat, "minute", None, create=True))
        self.enterContext(
            patch("socket.create_connection", side_effect=AssertionError("offline test"))
        )
        self.smtp = Mock()
        self.smtp.send_message.return_value = {}
        self.enterContext(
            patch.multiple(
                io,
                _cached=None,
                _until=0,
                _imap=Mock(return_value=object()),
                _smtp=Mock(return_value=self.smtp),
                _authenticated=Mock(return_value=True),
            )
        )
        pair.init()
        app.init()
        bridge.ACTIVE.touch()
        bridge.heartbeat(True)
        status, session = bridge.create("test-session")
        self.assertEqual(status, 201)
        self.address = session["address"]
        alias = self.address.split("+")[1].split("@")[0]
        pair.register(WORKSPACE, alias, session["expires"])
        self.ticket = uuid4()
        self.agent = SimpleNamespace(
            linked=True,
            offset=0,
            rate=lambda n: n < app.SENDER_LIMIT,
            guards=SimpleNamespace(
                pii=lambda *a, **kw: [], injection=lambda _: SimpleNamespace(suspected=False)
            ),
            signature="test",
            split=lambda draft: (draft, "test"),
            ingest=Mock(side_effect=lambda *args: (self.ticket, 7, uuid4())),
            read=self.read,
        )
        self.draft = SHIPPED
        self.uid = 0
        self.poll()  # Establish the initial mailbox cursor.
        self.poll("Has RO-1013 shipped?")
        self.assertEqual(self.log()["state"], "sent")
        self.parent = self.smtp.send_message.call_args.args[0]["Message-ID"]

    def read(self, ticket, msg, ref, history):
        # A synthetic final draft from the agent. No model or order system.
        return dict(
            status="resolved",
            status_reason=None,
            processed_at=True,
            delivery="sent",
            autonomous=True,
            trusted=True,
            draft_kind="reply",
            draft=self.draft,
            draft_id="draft-" + str(ticket[2]),
            outbound_id="out-" + str(ticket[2]),
            inbound_text=msg.get_content().strip(),
            classification=dict(
                primary=dict(intent="order_status", confidence=0.95),
                secondary=[],
                urgency="normal",
                injection_suspected=False,
                entities={"amounts": []},
            ),
        )

    def log(self):
        return app.transcript.read(WORKSPACE, self.ticket)

    def poll(self, *questions):
        batch = {}
        for question in questions:
            self.uid += 1
            msg = EmailMessage()
            msg["From"] = "buyer@example.test"
            msg["Return-Path"] = "<buyer@example.test>"
            msg["To"] = msg["Delivered-To"] = self.address
            msg["Message-ID"] = f"<message-{self.uid}@example.test>"
            msg["Subject"] = "Order update" if self.uid == 1 else "Re: Order update"
            if self.uid > 1:
                msg["In-Reply-To"] = self.parent
            msg.set_content(question)
            batch[self.uid] = msg.as_bytes()
        uids = " ".join(map(str, batch)).encode()
        with (
            patch.object(io, "_select", return_value=(1, self.uid + 1)),
            patch.object(io, "_request", return_value=[uids]),
            patch.object(io, "_fetch", side_effect=lambda conn, uid, header: batch[uid]),
        ):
            app.step("", self.agent, self.agent)

    def test_followup_reuses_ticket_and_preserves_buyer_text(self):
        self.draft = "There is no confirmed arrival date yet."
        self.poll(ASK)
        first, followup = self.log()["turns"]
        self.assertEqual((first["state"], followup["state"]), ("sent", "sent"))
        self.assertTrue(first["outbound"].startswith(SHIPPED))
        self.assertEqual(self.smtp.send_message.call_count, 2)
        self.assertEqual(followup["inbound"], ASK)
        initial, latest = [call.args[0] for call in self.agent.ingest.call_args_list]
        self.assertEqual(latest["In-Reply-To"], initial["Message-ID"])
        self.assertEqual(latest.get_content().strip(), "Regarding PO RO-1013:\n\n" + ASK)
        sent = self.smtp.send_message.call_args.args[0]
        self.assertEqual(sent["In-Reply-To"], "<message-2@example.test>")
        self.assertEqual(sent.get_content().strip(), followup["outbound"])

    def test_gap_second_followup_consumed_without_ingestion(self):
        # Both messages reply to the same parent. Queue the second before advancing the cursor.
        self.poll("Has it shipped?", "Please have a supervisor review my refund.")
        with app.old.private() as db:
            self.assertEqual(db.execute("SELECT cursor FROM mailbox").fetchone()[0], 3)
        self.assertEqual(self.agent.ingest.call_count, 2)  # Initial message + first follow-up only.
        texts = [t["inbound"] for t in self.log()["turns"]]
        self.assertEqual(texts, ["Has RO-1013 shipped?", "Has it shipped?"])

    def test_date_preserved_in_ticket_and_receipt(self):
        question = "Will RO-1013 arrive by 2030-01-15?"
        self.poll(question)
        self.assertEqual(self.log()["turns"][-1]["inbound"], question)
        self.assertEqual(self.agent.ingest.call_args.args[0].get_content().strip(), question)

    def test_duration_does_not_change_order(self):
        self.poll("What if it is 2 days late?")
        self.assertEqual(len(self.log()["turns"]), 2)
        self.assertIn("2 days", self.agent.ingest.call_args.args[0].get_content().strip())

    def test_conflicting_draft_is_not_delivered(self):
        self.draft = "The estimated arrival is 15 January 2030. The shipment has not departed."
        self.poll(ASK)
        self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_private_number_does_not_inherit_order(self):
        sanitized = app.ai._clean(self.agent.guards, "Can you check PO AB-12345678?")
        self.assertNotIn("12345678", sanitized)
        self.assertIsNone(app.order_context.normalize_followup(sanitized, "RO-1013", "B-12931"))

    def test_human_request_visible_for_review(self):
        self.poll("Please let a human review this.")
        log = self.log()
        self.assertEqual(len(log["turns"]), 2)
        self.assertTrue(log["desk_available"])
        self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_twenty_messages_same_conversation(self):
        for turn in range(2, 21):
            self.poll("Has it shipped?")
            self.assertEqual(self.smtp.send_message.call_count, turn)
            self.parent = self.smtp.send_message.call_args.args[0]["Message-ID"]
        self.assertIn("now closed", self.log()["turns"][-1]["outbound"])
        self.poll("Is it late?")
        self.assertEqual(self.smtp.send_message.call_count, 20)

    def test_gap_inline_text_is_cut_after_a_quote(self):
        raw = "When will it arrive?\n> Our earlier message\nCan a supervisor review the refund?"
        self.assertEqual(io._new_text(raw), "When will it arrive?")
