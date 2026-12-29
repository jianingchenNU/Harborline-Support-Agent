# Match literal CJK punctuation and typographic apostrophes in buyer mail.
# ruff: noqa: RUF001
"""Offline checks on public order facts, review requests and full replies."""

# ruff: noqa: PT009, PT027
import unittest
from types import SimpleNamespace as NS

import mail_service as app


class Wording(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = app
        cls.guards = NS(pii=lambda *a, **k: [], injection=lambda _: NS(suspected=False))

    def clean(self, raw):
        return self.app.ai._clean(self.guards, raw)

    def followup(self, raw, ref="RO-1013"):
        return self.app.order_context.normalize_followup(
            self.clean(raw), ref, self.app.BUYERS[ref][0]
        )

    def test_human_requests_held_but_visible(self):
        for text in (
            "Please let a human review this.",
            "我需要人工客服。",
            "Please ask a supervisor.",
        ):
            self.assertTrue(self.clean(text))
            self.assertTrue(self.app.sensitive(text))
            self.assertTrue(self.followup(text))
        self.assertFalse(self.clean("Please let a human review my password."))
        self.assertTrue(self.app.ai._RISK.search("human"))
        self.assertTrue(self.app.ai._RISK.search("人工客服"))

    def test_public_dates_and_units_preserved(self):
        for text in (
            "Can it arrive by 2030-01-15?",
            "Is it 2 days late?",
            "Allow 3 business days.",
            "Have 3 cartons shipped?",
            "Is 1 box late?",
            "到港日是2030年1月15日吗?",
            "晚了2天",
            "还有3箱",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.clean(text), text)
                self.assertEqual(self.followup(text), "Regarding PO RO-1013:\n\n" + text)
        self.assertEqual(self.followup("订单RO-1013发货了吗?"), "订单RO-1013发货了吗?")
        self.assertEqual(self.followup("When will ro-1013 arrive?"), "When will RO-1013 arrive?")
        self.assertEqual(self.followup("Is RO-1013 2 days late?"), "Is RO-1013 2 days late?")
        self.assertIsNone(self.followup("订单FI-1007发货了吗?"))

    def test_unknown_order_and_private_numbers_do_not_inherit(self):
        for text in (
            "What about PO AB-12345678?",
            "Try SO-2026-12345.",
            "What about PO 2030-01-15?",
            "another order",
            "new PO",
            "order 981",
            "Is it 2030-02-29?",
            "Try 555-111-1212",
            "RO-10130",
            "PO AB-RO-1013",
            "FI-1007 and RO-1013",
            "单号12345678",
            "Call me at 1234567890",
            "My birthday is 2030-01-15",
            "新订单 FI-1007",
            "新订单",
            "换个订单",
            "另一份订单",
            "请查别的订单",
            "Switch to the order",
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.followup(text))
        self.assertNotIn("12345678", self.clean("What about PO AB-12345678?"))

    def test_human_recheck_uses_same_text(self):
        raw = "Please ask a human. Is it 2 days late as of 2030-01-15?"
        mail = self.app.mailio._Verified(
            "demo",
            "buyer@example.org",
            raw,
            "<question@example.org>",
            "Re: Order",
            "<hl." + "b" * 32 + "@gmail.com>",
        )
        buyer, address = self.app.BUYERS["RO-1013"]
        turn = dict(subject=mail.subject, inbound=raw)
        msg = dict(buyer_id=buyer, from_addr=address, body_text="Regarding PO RO-1013:\n\n" + raw)
        self.app.desk_send._content(self.app, NS(guards=self.guards), mail, turn, msg)
        with self.assertRaises(ValueError):
            self.app.desk_send._content(
                self.app, NS(guards=self.guards), mail, {**turn, "inbound": "different"}, msg
            )

    def test_no_payment_or_approval_language(self):
        risk = self.app.policy.risk
        for text in (
            "Your order has been sent.",
            "Your package was sent on 2030-01-15.",
            "We have sent you the order confirmation.",
            "We cannot guarantee a refund.",
            "我们已经收到您的退款申请。",
            "您好，我们已收到您的退款申请，正在复核中。",
            "您的退款申请目前正在审核中。",
            "我们正在评估您的退款申请。",
        ):
            self.assertFalse(risk(text), text)
        for text in (
            "Your refund has been sent.",
            "It has been sent.",
            "We approved a refund.",
            "Your order was sent and the refund was approved.",
            "您的退款已到账。",
            "我们已经收到您的退款申请，已批准。",
            "我们已批准退款。",
            "已退款。",
            "已补偿。",
            "We have sent you $5.",
            "Your discount is 20%.",
            "https://example.org",
            "Please share a password.",
        ):
            self.assertTrue(risk(text), text)

    def auto(self, draft, prior=True):
        text = "Regarding PO RO-1013:\n\nDo you have a confirmed arrival date?"
        backend = NS(
            linked=True, guards=self.guards, signature="test", split=lambda body: (body, "test")
        )
        row = dict(
            autonomous=True,
            trusted=True,
            status="resolved",
            status_reason=None,
            processed_at=True,
            delivery="sent",
            draft_id="draft",
            outbound_id="out",
            inbound_text=text,
            draft_kind="reply",
            draft=draft,
            classification=dict(
                primary=dict(intent="order_status", confidence=0.98),
                secondary=[],
                urgency="normal",
                injection_suspected=False,
                entities={"amounts": []},
            ),
        )
        return self.app.automatic(backend, row, text, "RO-1013", prior_shipped=prior)

    def test_prior_claim_cannot_override_current_evidence(self):
        for line in (
            "The shipment has not departed.",
            "It hasn't shipped.",
            "Departure pending.",
            "It is awaiting dispatch.",
            "We cancelled this shipment.",
            "The order is unshipped.",
            "The cargo is still at the warehouse.",
            "Your previous update was incorrect.",
        ):
            for prefix in ("", "RO-1013 has shipped. "):
                draft = prefix + "The estimated arrival is 15 January 2030. " + line
                self.assertFalse(self.auto(draft)[0], draft)
        self.assertFalse(self.auto("There is no confirmed arrival date yet.", prior=False)[0])
        self.assertFalse(self.auto("The ETA is tentative. We will issue a refund.")[0])

    def test_compatible_eta_continuation(self):
        for draft, prior in (
            ("There is no confirmed arrival date yet.", True),
            (
                "The current plan shows arrival at Felixstowe on 15 December 2030, "
                "but this is a planned date and may change.",
                True,
            ),
            (
                "Your order RO-1013 has shipped. The planned arrival on "
                "15 December 2030 is not yet confirmed.",
                False,
            ),
        ):
            reply, kind = self.auto(draft, prior)
            self.assertEqual(kind, "shipping_summary", draft)
            self.assertIn("waiting for a firm arrival date", reply)
            self.assertNotIn("2030", reply)
