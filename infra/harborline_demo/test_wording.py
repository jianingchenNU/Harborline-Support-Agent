# Match literal CJK punctuation and typographic apostrophes in buyer mail.
# ruff: noqa: RUF001
"""Offline checks on public order facts, review requests and full replies."""

# ruff: noqa: PT009, PT027
import unittest
from types import SimpleNamespace as NS

import mail_service as app
from test_order_facts import WAITING, evidence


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

    def test_human_first_line_stays_first_for_worker_latch(self):
        for raw in ("HUMAN", "\n  human! \nPlease take over.", "**Human**"):
            self.assertEqual(self.followup(raw), self.clean(raw))
        self.assertIsNone(self.followup("HUMAN\nCheck FI-1007 instead."))
        self.assertIn("RO-1013", self.followup("Please ask a human."))

    def test_greeting_does_not_discard_the_question(self):
        for raw in (
            "Thanks!\nWhen should I expect it to arrive?",
            "Thanks,\n\nDo you have a confirmed delivery date?",
            "Thanks!\n请问什么时候到货?",
            "我想再确认一下请问这批货物预计什么时候可以送达我们的目的港呢?",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(self.clean(raw), raw)
                self.assertIn("RO-1013", self.followup(raw))
        self.assertEqual(self.clean("ETA?\nThanks,\nBuyer Name"), "ETA?")
        self.assertEqual(self.clean("Thanks,\nBuyer Name"), "")
        self.assertFalse(self.clean("编号" + "a3" * 16 + "请查收"))
        self.assertFalse(self.clean("Thanks!\nCan I share a password?"))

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

    def auto(
        self,
        draft=None,
        *,
        question="When should I expect it to arrive?",
        ref="RO-1013",
        intent="order_status",
        linked=True,
        **changes,
    ):
        text = "Regarding PO " + ref + ":\n\n" + question
        backend = NS(linked=linked, guards=self.guards)
        row = dict(
            autonomous=True,
            trusted=True,
            processed_at=True,
            delivery="sent",
            status="resolved",
            status_reason=None,
            draft_kind="reply",
            draft_id="draft",
            outbound_id="out",
            inbound_text=text,
            draft_checked=True,
            erp=evidence(),
            classification=dict(
                primary=dict(intent=intent, confidence=0.98),
                secondary=[],
                urgency="normal",
                injection_suspected=False,
                entities={"amounts": []},
            ),
        )
        if draft is not None:
            row["draft"] = draft
        row.update(changes)
        if linked:
            return self.app.automatic(backend, row, text, ref, turn=2)
        return self.app.screen(backend, row, text, ref)

    def test_no_draft_text_needed_and_no_generated_prose_can_escape(self):
        # V2 and V3.1 made different decisions for equivalent English phrasing.
        # Even nonsensical drafts cannot change the verified facts or the reply.
        for linked in (False, True):
            for draft in (
                None,
                "",
                "We do not have a confirmed arrival date yet.",
                "We don't have a confirmed arrival date yet.",
                "日期尚未确定。",
                "It was cancelled. Contact private@example.test to get a refund.",
                "Your shipment will arrive tomorrow.",
                "x" * 5000,
            ):
                body, kind = self.auto(draft, linked=linked)
                self.assertEqual(kind, "shipping_summary")
                self.assertEqual(body.split("\n\n")[0], WAITING)
                self.assertNotIn("private@", body)

    def test_missing_mismatched_and_failed_results_never_use_convincing_prose(self):
        bad = evidence()
        bad["order"]["matched"] = False
        for facts, code in (
            (None, "erp_missing"),
            ({}, "erp_missing"),
            (bad, "erp_mismatch"),
            (evidence(status="CANCELLED"), "erp_unsupported"),
        ):
            self.assertEqual(self.auto(WAITING, erp=facts), ("", code))

    def test_input_and_core_holds_precede_structured_summary(self):
        for change in (
            dict(trusted=False),
            dict(autonomous=False),
            dict(processed_at=None),
            dict(delivery="pending"),
            dict(draft_checked=False),
            dict(draft_id=None),
            dict(status="human_review"),
            dict(status="awaiting_approval"),
            dict(outbound_id=None),
            dict(
                status="awaiting_customer",
                status_reason="needs_info",
                draft_kind="clarifying_question",
            ),
            dict(inbound_text="Someone else's message"),
            dict(question="HUMAN"),
            dict(question="I want a refund."),
            dict(question="请转人工客服"),
        ):
            self.assertFalse(self.auto(WAITING, **change)[0], change)

    def test_cannot_upgrade_a_classification_verdict(self):
        for values in (
            dict(injection_suspected=True),
            dict(secondary=["damage_claim"]),
            dict(primary=dict(intent="order_status", confidence=0.79)),
            dict(urgency="high"),
            dict(entities={"amounts": [10]}),
        ):
            c = dict(
                primary=dict(intent="order_status", confidence=0.95),
                injection_suspected=False,
                secondary=[],
                urgency="normal",
                entities={"amounts": []},
            )
            c.update(values)
            self.assertFalse(self.auto(classification=c)[0])

    def test_verified_damage_question_does_not_authorize_a_claim(self):
        params = dict(
            intent="damage_claim",
            ref="FI-1007",
            question="What if an item is damaged?",
            erp=evidence(status="DELIVERED", fisher=True),
            status="awaiting_customer",
            status_reason="needs_info",
            draft_kind="clarifying_question",
        )
        result, kind = self.auto("Your refund was approved.", **params)
        self.assertIn("packaging", result)
        self.assertNotIn("approved", result)
        self.assertEqual(kind, "ai_text")
        self.assertFalse(self.auto(**{**params, "erp": None})[0])
        self.assertFalse(self.auto(**{**params, "question": "Can you refund my order?"})[0])

    def test_draft_query_links_only_same_message_and_never_selects_ai_prose(self):
        self.assertIn("v.draft_id=d.id AND v.ticket_id=t.id AND v.message_id=m.id", app.QUERY)
        self.assertNotIn("THEN d.body_text", app.QUERY)
        self.assertNotIn("d.facts", app.QUERY)
