# ruff: noqa: PT009, PT027
"""M2 gate fixes in the addon: claim payout cap (G1), claim quantity cap (G2), cancel fee
invoice (G7).

API assumed (design m23 "M2 gate fixes" / "Owner decisions"):

* `hl_book_credit_note` / `hl_book_refund` take `claim_id` (int id of a `harborline.claim`,
  optional); the claim must belong to the order; the credit note stores it in
  `x_hl_claim_id` (Many2one `harborline.claim`, readonly, indexed, not copied); in the same
  transaction: credited on the claim + amount > claim value (sum of line quantity x the order
  line's price_unit) raises ValidationError "claim payout exceeds claim value".
* `hl_create_claim` raises ValidationError "claim quantity exceeds the ordered quantity" when a
  line's quantity + the quantity of the same order line on every claim that is not rejected
  (draft, submitted, approved, resolved; round 2 R1) exceeds the ordered quantity.
* `hl_book_credit_note` / `hl_book_refund` with the `claim_id` of a rejected claim raise
  ValidationError "claim is rejected" (round 2 R1).
* `account.move.x_hl_fee_for_order_id` marks the cancellation-fee invoice (round 2 R2).
* `hl_cancel_order` takes `fee` (float, default 0.0): fee > 0 books ONE posted customer invoice
  (`out_invoice`, `invoice_origin` = the order name, amount_total = fee) in the same transaction
  and returns `fee_invoice_id` / `fee_invoice_number` (None when there is no fee); never a
  credit note or a payment.
"""

import uuid

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from .test_gateway_helpers import INTEGRATION_GROUPS

CAP_MSG = "claim payout exceeds claim value"
QTY_MSG = "claim quantity exceeds the ordered quantity"


def idem():
    return {"idempotency_key": f"t-{uuid.uuid4().hex}", "payload_hash": "0" * 64}


@tagged("post_install", "-at_install")
class TestClaimPayoutAndFee(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env["res.partner"].create({"name": "HL Payout Buyer", "is_company": True})
        cls.contact = env["res.partner"].create(
            {"name": "HL Payout Contact", "parent_id": cls.company.id, "type": "contact"}
        )
        cls.product = env["product.product"].create(
            {"name": "HL Payout Widget", "default_code": "HL-PAY-1", "list_price": 100.0}
        )
        cls.integration = new_test_user(cls.env, login="hl_payout_it", groups=INTEGRATION_GROUPS)

    # --- arrangement --------------------------------------------------------------------
    def _order(self, qty=10.0, price=100.0):
        order = self.env["sale.order"].create(
            {
                "partner_id": self.contact.id,
                "order_line": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": qty,
                            "price_unit": price,
                            "tax_ids": [(6, 0, [])],
                        },
                    )
                ],
            }
        )
        order.action_confirm()
        return order

    def _paid_invoice(self, order):
        line = order.order_line
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": order.partner_id.id,
                "invoice_origin": order.name,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "quantity": line.product_uom_qty,
                            "price_unit": line.price_unit,
                            "tax_ids": [(6, 0, [])],
                        },
                    )
                ],
            }
        )
        invoice.action_post()
        self.env["account.payment.register"].with_context(
            active_model="account.move", active_ids=invoice.ids, dont_redirect_to_payments=True
        ).create({}).action_create_payments()
        return invoice

    def _claim(self, order, qty, state="submitted", amount=0.0):
        return self.env["harborline.claim"].create(
            {
                "order_id": order.id,
                "claim_type": "damage",
                "state": state,
                "line_ids": [
                    (
                        0,
                        0,
                        {"order_line_id": order.order_line.id, "quantity": qty, "amount": amount},
                    )
                ],
            }
        )

    def _version(self, order):
        order.invalidate_recordset(["x_hl_version"])
        return order.x_hl_version

    def _book(self, order, invoice, amount, claim=None, refund=False):
        method = "hl_book_refund" if refund else "hl_book_credit_note"
        kwargs = {"claim_id": claim.id} if claim else {}
        return getattr(order.with_user(self.integration), method)(
            buyer_id=self.company.id,
            expected_version=self._version(order),
            amount=amount,
            reason="t",
            source_invoice_id=invoice.id,
            **kwargs,
            **idem(),
        )

    def _credited(self, claim):
        moves = self.env["account.move"].search(
            [("move_type", "=", "out_refund"), ("x_hl_claim_id", "=", claim.id)]
        )
        return sum(moves.mapped("amount_total"))

    # --- G1: the field ---------------------------------------------------------------------
    def test_credit_note_has_a_claim_field(self):
        field = self.env["account.move"]._fields["x_hl_claim_id"]
        self.assertEqual(field.type, "many2one")
        self.assertEqual(field.comodel_name, "harborline.claim")
        self.assertTrue(field.readonly)
        self.assertTrue(field.index)
        self.assertFalse(field.copy)

    # --- G1: the payout cap ------------------------------------------------------------------
    def test_credit_note_stores_the_claim_and_draws_down_its_value(self):
        order = self._order(qty=10.0, price=100.0)
        invoice = self._paid_invoice(order)
        claim = self._claim(order, 3.0, amount=0.0)  # value 3 x 100 = 300, whatever `amount` says
        res = self._book(order, invoice, 200.0, claim)
        move = self.env["account.move"].browse(res["move_id"])
        self.assertEqual(move.x_hl_claim_id, claim)
        with self.assertRaises(ValidationError, msg=CAP_MSG), self.cr.savepoint():
            self._book(order, invoice, 100.01, claim)  # 200 + 100.01 > 300
        self.assertEqual(self._credited(claim), 200.0)
        self._book(order, invoice, 100.0, claim)  # exactly the rest
        self.assertEqual(self._credited(claim), 300.0)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._book(order, invoice, 0.01, claim)

    def test_the_error_message_names_the_cap(self):
        order = self._order()
        invoice = self._paid_invoice(order)
        claim = self._claim(order, 1.0)
        with self.assertRaisesRegex(ValidationError, CAP_MSG), self.cr.savepoint():
            self._book(order, invoice, 100.01, claim)

    def test_credit_and_refund_share_the_claim_budget(self):
        order = self._order()
        invoice = self._paid_invoice(order)
        claim = self._claim(order, 3.0)
        self._book(order, invoice, 100.0, claim)
        self._book(order, invoice, 100.0, claim, refund=True)
        self.assertEqual(self._credited(claim), 200.0)
        for refund in (False, True):
            with self.assertRaisesRegex(ValidationError, CAP_MSG), self.cr.savepoint():
                self._book(order, invoice, 100.01, claim, refund=refund)
        self._book(order, invoice, 100.0, claim, refund=True)
        self.assertEqual(self._credited(claim), 300.0)

    def test_the_refused_booking_writes_nothing(self):
        order = self._order()
        invoice = self._paid_invoice(order)
        claim = self._claim(order, 1.0)
        before = (self._version(order), self.env["account.move"].search_count([]))
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._book(order, invoice, 100.01, claim)
        self.assertEqual((self._version(order), self.env["account.move"].search_count([])), before)

    def test_claims_are_independent_budgets(self):
        order = self._order()
        invoice = self._paid_invoice(order)
        first, second = self._claim(order, 1.0), self._claim(order, 1.0)
        self._book(order, invoice, 100.0, first)
        self._book(order, invoice, 100.0, second)
        self.assertEqual((self._credited(first), self._credited(second)), (100.0, 100.0))

    def test_without_a_claim_nothing_is_capped_by_a_claim(self):
        order = self._order()
        invoice = self._paid_invoice(order)
        claim = self._claim(order, 1.0)
        res = self._book(order, invoice, 500.0)  # no claim_id: only the paid cap applies
        self.assertFalse(self.env["account.move"].browse(res["move_id"]).x_hl_claim_id)
        self.assertEqual(self._credited(claim), 0.0)

    def test_a_claim_of_another_order_is_refused(self):
        order, other = self._order(), self._order()
        invoice = self._paid_invoice(order)
        foreign = self._claim(other, 1.0)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._book(order, invoice, 10.0, foreign)
        self.assertEqual(self._credited(foreign), 0.0)

    def test_a_replayed_booking_draws_down_once(self):
        order = self._order()
        invoice = self._paid_invoice(order)
        claim = self._claim(order, 1.0)
        key = idem()
        args = {
            "buyer_id": self.company.id,
            "expected_version": self._version(order),
            "amount": 60.0,
            "reason": "t",
            "source_invoice_id": invoice.id,
            "claim_id": claim.id,
            **key,
        }
        first = order.with_user(self.integration).hl_book_credit_note(**args)
        again = order.with_user(self.integration).hl_book_credit_note(**args)
        self.assertEqual(first, again)
        self.assertEqual(self._credited(claim), 60.0)

    # --- G2: the claim quantity cap -----------------------------------------------------------
    def _create_claim(self, order, qty, **kw):
        return order.with_user(self.integration).hl_create_claim(
            buyer_id=self.company.id,
            claim_type="damage",
            lines=[{"order_line_id": order.order_line.id, "quantity": qty, "amount": 0.0}],
            description="d",
            **idem(),
            **kw,
        )

    def test_claim_quantity_above_the_ordered_quantity_is_refused(self):
        order = self._order(qty=10.0)
        with self.assertRaisesRegex(ValidationError, QTY_MSG), self.cr.savepoint():
            self._create_claim(order, 1_000_000.0)
        self.assertFalse(self.env["harborline.claim"].search([("order_id", "=", order.id)]))
        self.assertTrue(self._create_claim(order, 10.0)["claim_id"])  # exactly the ordered qty

    def test_claim_quantities_add_up_over_open_claims(self):
        order = self._order(qty=10.0)
        self._create_claim(order, 6.0)
        with self.assertRaisesRegex(ValidationError, QTY_MSG), self.cr.savepoint():
            self._create_claim(order, 5.0)  # 6 + 5 > 10
        self.assertTrue(self._create_claim(order, 4.0)["claim_id"])
        with self.assertRaisesRegex(ValidationError, QTY_MSG), self.cr.savepoint():
            self._create_claim(order, 1.0)

    def test_every_claim_but_a_rejected_one_counts(self):
        # M2 gate round 2 (R1): draft, submitted, approved AND resolved claims hold their units;
        # only a rejected claim frees them (it used to be "resolved claims do not count", which
        # let a paid-out claim be filed and paid again).
        order = self._order(qty=20.0)
        self._claim(order, 4.0, state="approved")
        self._claim(order, 4.0, state="rejected")
        self._claim(order, 4.0, state="resolved")
        self._claim(order, 4.0, state="draft")
        self._claim(order, 4.0, state="submitted")  # 4 + 4 + 4 + 4 = 16 counted, 4 rejected
        self.assertTrue(self._create_claim(order, 4.0)["claim_id"])  # exactly the 4 left
        with self.assertRaisesRegex(ValidationError, QTY_MSG), self.cr.savepoint():
            self._create_claim(order, 1.0)

    def test_a_resolved_claim_blocks_a_new_claim_on_the_same_units(self):
        order = self._order(qty=10.0)
        self._claim(order, 10.0, state="resolved")
        with self.assertRaisesRegex(ValidationError, QTY_MSG), self.cr.savepoint():
            self._create_claim(order, 1.0)

    def test_rejecting_a_claim_gives_its_units_back(self):
        order = self._order(qty=10.0)
        claim = self._claim(order, 10.0, state="submitted")
        with self.assertRaisesRegex(ValidationError, QTY_MSG), self.cr.savepoint():
            self._create_claim(order, 1.0)
        claim.state = "rejected"
        self.assertTrue(self._create_claim(order, 10.0)["claim_id"])

    # --- R1: no payout on a rejected claim ------------------------------------------------------
    def test_payouts_on_a_rejected_claim_are_refused(self):
        order = self._order()
        invoice = self._paid_invoice(order)
        claim = self._claim(order, 3.0, state="rejected")
        before = self.env["account.move"].search_count([])
        for refund in (False, True):
            with self.assertRaisesRegex(ValidationError, "claim is rejected"), self.cr.savepoint():
                self._book(order, invoice, 10.0, claim, refund=refund)
        self.assertEqual(self.env["account.move"].search_count([]), before)
        self.assertEqual(self._credited(claim), 0.0)

    def test_payouts_on_a_resolved_claim_still_draw_down_its_value(self):
        order = self._order()
        invoice = self._paid_invoice(order)
        claim = self._claim(order, 3.0, state="resolved")  # value 300
        self._book(order, invoice, 300.0, claim)
        with self.assertRaisesRegex(ValidationError, CAP_MSG), self.cr.savepoint():
            self._book(order, invoice, 0.01, claim)

    # --- G7: the cancel fee ------------------------------------------------------------------
    def _cancel(self, order, **kw):
        return order.with_user(self.integration).hl_cancel_order(
            buyer_id=self.company.id, expected_version=self._version(order), **kw, **idem()
        )

    def test_cancel_with_a_fee_books_one_customer_invoice(self):
        order = self._order()
        moves_before = self.env["account.move"].search([("invoice_origin", "=", order.name)])
        res = self._cancel(order, fee=150.0)
        self.assertEqual(order.state, "cancel")
        new = self.env["account.move"].search([("invoice_origin", "=", order.name)]) - moves_before
        self.assertEqual(len(new), 1)
        self.assertEqual((new.move_type, new.state), ("out_invoice", "posted"))
        self.assertAlmostEqual(new.amount_total, 150.0, places=2)
        self.assertEqual(new.commercial_partner_id, self.company)
        self.assertEqual(new.x_hl_fee_for_order_id, order)  # how the gateway names a fee invoice
        self.assertEqual(res["fee_invoice_id"], new.id)
        self.assertEqual(res["fee_invoice_number"], new.name)
        self.assertFalse(
            self.env["account.move"].search(
                [("move_type", "=", "out_refund"), ("invoice_origin", "=", order.name)]
            )
        )
        self.assertFalse(new.matched_payment_ids)  # never paid or netted

    def test_cancel_without_a_fee_books_no_invoice(self):
        for kw in ({}, {"fee": 0.0}):
            order = self._order()
            res = self._cancel(order, **kw)
            self.assertEqual(order.state, "cancel")
            self.assertFalse(self.env["account.move"].search([("invoice_origin", "=", order.name)]))
            self.assertIsNone(res["fee_invoice_id"])
            self.assertIsNone(res["fee_invoice_number"])

    def test_cancel_never_refunds_a_paid_deposit(self):
        order = self._order()
        invoice = self._paid_invoice(order)
        before = self.env["account.move"].search([("move_type", "=", "out_refund")])
        paid_before = invoice.amount_total - invoice.amount_residual
        self._cancel(order, fee=150.0)
        self.assertEqual(
            self.env["account.move"].search([("move_type", "=", "out_refund")]), before
        )
        invoice.invalidate_recordset(["amount_residual"])
        self.assertEqual(invoice.amount_total - invoice.amount_residual, paid_before)

    def test_a_negative_fee_is_refused_and_the_order_stays(self):
        order = self._order()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._cancel(order, fee=-1.0)
        self.assertNotEqual(order.state, "cancel")
