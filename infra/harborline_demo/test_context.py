# Use unittest assertions so these tests run without pytest.
# ruff: noqa: PT009
"""Offline mail-context tests. Run with python -m unittest test_context."""

from email.message import EmailMessage
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import mail_service as app
from test_order_facts import evidence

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
        self.draft = None
        self.erp = evidence()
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
            draft_checked=True,
            erp=self.erp,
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

    def poll(self, *questions, sender="buyer@example.test", mid=None, more=False):
        batch = {}
        for question in questions:
            self.uid += 1
            msg = EmailMessage()
            msg["From"] = sender
            msg["Return-Path"] = f"<{sender}>"
            msg["To"] = msg["Delivered-To"] = self.address
            msg["Message-ID"] = mid or f"<message-{self.uid}@example.test>"
            msg["Subject"] = "Order update" if self.uid == 1 else "Re: Order update"
            if self.uid > 1:
                msg["In-Reply-To"] = self.parent
            msg.set_content(question)
            batch[self.uid] = msg.as_bytes()
        uids = " ".join(map(str, batch)).encode()
        with (
            patch.object(
                io, "_select", side_effect=[(1, self.uid + 1), (1, self.uid + 1 + int(more))]
            ),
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

    def test_fast_followups_are_distinct_turns_held_for_one_review(self):
        second = "Please have a supervisor review my refund."
        self.poll("Has it shipped?", second)
        with app.old.private() as db:
            self.assertEqual(db.execute("SELECT cursor FROM mailbox").fetchone()[0], 3)
            self.assertEqual(
                [r[0] for r in db.execute("SELECT result FROM claims ORDER BY rowid")],
                ["sent", "review", "review"],
            )
        self.assertEqual(self.agent.ingest.call_count, 3)
        log = self.log()
        self.assertEqual(
            [t["inbound"] for t in log["turns"]],
            ["Has RO-1013 shipped?", "Has it shipped?", second],
        )
        self.assertTrue(log["desk_available"])
        self.assertEqual(log["turns"][1]["reason"], "superseded_by_followup")
        self.assertEqual(self.smtp.send_message.call_count, 1)
        initial, older, latest = [call.args[0] for call in self.agent.ingest.call_args_list]
        self.assertEqual(older["In-Reply-To"], initial["Message-ID"])
        self.assertEqual(latest["In-Reply-To"], older["Message-ID"])
        app.init()
        self.poll()
        self.assertTrue(self.log()["desk_available"])
        self.assertEqual(self.agent.ingest.call_count, 3)
        self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_followup_during_processing_and_third_sibling(self):
        def waiting(*args):
            return {**self.read(*args), "processed_at": None, "delivery": None}

        self.agent.read = waiting
        self.poll("First question?")
        self.assertEqual(self.log()["state"], "analyzing")
        self.poll("Second question?")
        self.assertEqual(self.log()["state"], "analyzing")
        self.agent.read = self.read
        self.poll("Third question?")
        self.assertEqual(len(self.log()["turns"]), 4)
        self.assertTrue(self.log()["desk_available"])
        self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_do_not_send_stale_answer_while_more_uids_are_waiting(self):
        self.poll("Has it shipped?", more=True)
        self.assertEqual(self.log()["state"], "analyzing")
        self.poll("I also need to talk to a supervisor.")
        self.assertEqual(self.log()["state"], "review")
        self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_wrong_sender_old_parent_and_duplicate_cannot_displace_pending_reply(self):
        self.poll("Has it shipped?", more=True)
        self.poll("Refund?", sender="another@example.test", more=True)
        parent = self.parent
        self.parent = io.new_thread_id()
        self.poll("Refund?", more=True)
        self.parent = parent
        self.poll("Refund?", mid="<message-2@example.test>")
        self.assertEqual(self.agent.ingest.call_count, 2)
        self.assertEqual(self.smtp.send_message.call_count, 2)
        self.assertEqual(self.log()["state"], "sent")
        self.assertEqual(self.log()["turns"][-1]["inbound"], "Has it shipped?")

    def new_question(self, text):
        status, session = bridge.create("test-session")
        self.assertEqual(status, 201)
        self.address = session["address"]
        alias = self.address.split("+")[1].split("@")[0]
        pair.register(WORKSPACE, alias, session["expires"])
        self.ticket = uuid4()
        self.uid = 0
        app.old.record(1, 0)
        self.poll(text, mid=f"<human-{self.ticket}@example.test>")
        return self.agent.ingest.call_args.args[0]

    def test_first_message_human_with_single_known_order_can_be_taken(self):
        initial = self.new_question("HUMAN!\nCan you look into RO-1013?")
        self.assertEqual(initial["From"].addresses[0].addr_spec, app.BUYERS["RO-1013"][1])
        self.assertEqual(initial.get_content().splitlines()[0], "HUMAN!")
        self.assertEqual(self.log()["state"], "review")
        self.assertTrue(self.log()["desk_available"])
        self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_first_message_human_does_not_override_other_risks(self):
        for question in (
            "HUMAN!\nWhat about another order?",
            "Ask a supervisor about a refund for RO-1013.",
            "Ask a human about FI-1007 and RO-1013.",
        ):
            with self.subTest(question=question):
                initial = self.new_question(question)
                self.assertEqual(initial["From"].addresses[0].domain, "guest.example")
                self.assertEqual(self.log()["state"], "review")
                self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_overlapping_different_order_cannot_reuse_an_authenticated_order(self):
        self.poll("Has it shipped?", "How about FI-1007?")
        self.assertEqual(self.agent.ingest.call_count, 2)
        self.assertEqual(self.smtp.send_message.call_count, 1)
        self.assertEqual(self.log()["reason"], "different_order")
        self.assertFalse(self.log()["desk_available"])

    def test_human_command_keeps_first_line_and_waits_for_worker(self):
        self.agent.read = lambda *args: {**self.read(*args), "processed_at": None}
        self.poll("HUMAN!")
        msg = self.agent.ingest.call_args.args[0]
        self.assertEqual(msg.get_content().strip(), "HUMAN!")
        self.assertEqual(self.log()["state"], "analyzing")
        self.agent.read = lambda *args: {
            **self.read(*args),
            "status": "human_review",
            "classification": None,
        }
        self.poll()
        self.assertTrue(self.log()["desk_available"])
        self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_date_preserved_in_ticket_and_receipt(self):
        question = "Will RO-1013 arrive by 2030-01-15?"
        self.poll(question)
        self.assertEqual(self.log()["turns"][-1]["inbound"], question)
        self.assertEqual(self.agent.ingest.call_args.args[0].get_content().strip(), question)

    def test_duration_does_not_change_order(self):
        self.poll("What if it is 2 days late?")
        self.assertEqual(len(self.log()["turns"]), 2)
        self.assertIn("2 days", self.agent.ingest.call_args.args[0].get_content().strip())

    def test_conflicting_erp_facts_are_not_delivered(self):
        self.erp["tracking"]["status"] = "DELIVERED"
        self.draft = SHIPPED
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

    def test_inline_text_is_preserved_and_held(self):
        raw = "When will it arrive?\n> Our earlier message\nCan a supervisor review the refund?"
        text = "When will it arrive?\nCan a supervisor review the refund?"
        self.assertEqual(io._new_text(raw), text)
        self.poll(raw)
        self.assertEqual(self.log()["turns"][-1]["inbound"], text)
        self.assertTrue(self.log()["desk_available"])
        self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_quoted_block_strips_sensitive_history_but_not_buyer_text(self):
        question = "Has it shipped?"
        quoted = "On Friday, Harborline Demo\n<" + io.ACCOUNT + "> wrote:\n> A refund\n> HUMAN"
        self.assertEqual(io._new_text(question + "\n\n" + quoted), question)
        self.assertEqual(io._new_text(quoted), "")
        self.assertEqual(
            io._new_text("On what date did it ship?\nHarborline Demo wrote:\n> Our answer"),
            "On what date did it ship?",
        )
        self.assertEqual(
            io._new_text(question + "\n-----Original Message-----\nPlease refund me"), question
        )
        self.poll(question + "\n\n" + quoted)
        self.assertEqual(self.log()["turns"][-1]["inbound"], question)
        self.assertEqual(self.smtp.send_message.call_count, 2)

    def test_inline_unquoted_text_after_attribution_never_auto_sends(self):
        question = "On Friday, Harborline Demo wrote:\n> Hello.\nHas it shipped?\n> Goodbye."
        self.poll(question)
        self.assertEqual(self.log()["turns"][-1]["inbound"], "Has it shipped?")
        self.assertTrue(self.log()["desk_available"])
        self.assertEqual(self.smtp.send_message.call_count, 1)
