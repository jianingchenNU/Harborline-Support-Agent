"""Exercise verified, per-message evidence and Gmail correlation across a listener restart."""

# ruff: noqa: PT009
from unittest import TestCase

import test_context as fixture
from test_order_facts import WAITING, evidence


class ShippingConversation(TestCase):
    log = fixture.MailContext.log
    read = fixture.MailContext.read
    poll = fixture.MailContext.poll

    def setUp(self):
        fixture.MailContext.setUp(self)
        fixture.app.init()

    def test_receipt_wording_is_irrelevant_to_new_verified_erp_result(self):
        with fixture.pair.transaction() as db:
            db.execute(
                "UPDATE mail_turns SET outbound=? WHERE ordinal=1", ("Your earlier answer.",)
            )
        question = "Thanks!\nWhen should I expect it to arrive?"
        self.poll(question)
        first, last = self.log()["turns"]
        self.assertEqual(first["outbound"], "Your earlier answer.")
        self.assertEqual(last["inbound"], question)
        self.assertEqual(last["state"], "sent")
        self.assertEqual(last["outbound"].split("\n\n")[0], WAITING)
        self.assertEqual(self.smtp.send_message.call_count, 2)
        wire = self.smtp.send_message.call_args.args[0]
        self.assertEqual(wire["In-Reply-To"], "<message-2@example.test>")
        self.assertEqual(wire.get_content().strip(), last["outbound"])

    def test_real_receipt_cannot_replace_a_missing_current_lookup(self):
        self.erp = None
        self.draft = WAITING
        self.poll(fixture.ASK)
        self.assertEqual(self.log()["reason"], "erp_missing")
        self.assertTrue(self.log()["desk_available"])
        self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_changed_facts_before_claim_block_delivery(self):
        reads = []

        def changed(*args):
            row = self.read(*args)
            reads.append(1)
            if len(reads) > 1:
                row["erp"] = evidence(status="DELIVERED")
            return row

        self.agent.read = changed
        self.poll(fixture.ASK)
        self.assertEqual(self.log()["reason"], "reply_changed")
        self.assertEqual(self.smtp.send_message.call_count, 1)

    def test_latest_result_replaces_historical_status(self):
        self.erp = evidence(status="ARRIVED")
        self.poll(fixture.ASK)
        last = self.log()["turns"][-1]
        self.assertIn("arrived at the destination port", last["outbound"])
        self.assertNotIn("waiting", last["outbound"])
