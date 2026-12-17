# ruff: noqa: PT009, PT027
"""Tests for the gateway helper methods of harborline_trade (M1.5 part 2)."""

import uuid

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


def idem():
    """Fresh idempotency kwargs for a gateway helper call (every write helper requires them)."""
    return {"idempotency_key": f"t-{uuid.uuid4().hex}", "payload_hash": "0" * 64}


INTEGRATION_GROUPS = (
    "base.group_user,sales_team.group_sale_salesman_all_leads,account.group_account_invoice"
)


@tagged("post_install", "-at_install")
class TestFieldsAdded(TransactionCase):
    def test_refund_kind_selection(self):
        field = self.env["account.move"]._fields["x_hl_refund_kind"]
        self.assertEqual(field.type, "selection")
        self.assertEqual(
            [k for k, _ in field.selection],
            ["credit_note", "refund"],
        )
        self.assertFalse(field.copy)

    def test_source_invoice_field(self):
        field = self.env["account.move"]._fields["x_hl_source_invoice_id"]
        self.assertEqual(field.type, "many2one")
        self.assertEqual(field.comodel_name, "account.move")
        self.assertFalse(field.copy)

    def test_partner_currency_and_incoterm_fields(self):
        fields = self.env["res.partner"]._fields
        self.assertEqual(fields["x_hl_currency_id"].type, "many2one")
        self.assertEqual(fields["x_hl_currency_id"].comodel_name, "res.currency")
        self.assertEqual(fields["x_hl_incoterm_id"].type, "many2one")
        self.assertEqual(fields["x_hl_incoterm_id"].comodel_name, "account.incoterms")


@tagged("post_install", "-at_install")
class TestSourceInvoiceDoesNotReconcile(TransactionCase):
    """Linking a credit note by `x_hl_source_invoice_id` leaves the invoice open, unlike
    `reversed_entry_id` which auto-reconciles on post (erp-integration §10.7)."""

    def test_posting_a_linked_refund_keeps_the_invoice_residual(self):
        partner = self.env["res.partner"].create({"name": "HL Buyer Co", "is_company": True})
        product = self.env["product.product"].create({"name": "HL Widget", "list_price": 10.0})
        line = (0, 0, {"product_id": product.id, "quantity": 1, "price_unit": 100.0})
        invoice = self.env["account.move"].create(
            {"move_type": "out_invoice", "partner_id": partner.id, "invoice_line_ids": [line]}
        )
        invoice.action_post()
        residual = invoice.amount_residual
        self.assertEqual(residual, invoice.amount_total)
        refund = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "partner_id": partner.id,
                "x_hl_source_invoice_id": invoice.id,
                "invoice_line_ids": [line],
            }
        )
        refund.action_post()
        self.assertEqual(refund.state, "posted")
        self.assertEqual(refund.x_hl_source_invoice_id, invoice)
        self.assertFalse(refund.reversed_entry_id)
        invoice.invalidate_recordset(["amount_residual", "payment_state"])
        self.assertEqual(invoice.amount_residual, residual)
        self.assertNotEqual(invoice.payment_state, "paid")


@tagged("post_install", "-at_install")
class TestUpdateContact(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.partner"].create({"name": "HL Buyer GmbH", "is_company": True})
        cls.contact = cls.env["res.partner"].create(
            {
                "name": "HL Contact",
                "parent_id": cls.company.id,
                "type": "contact",
                "email": "contact@hl-buyer.example",
            }
        )
        cls.integration = new_test_user(cls.env, login="hl_helper_it", groups=INTEGRATION_GROUPS)
        cls.plain = new_test_user(cls.env, login="hl_helper_plain", groups="base.group_user")

    def test_salesman_can_update_name_phone_function(self):
        contact = self.contact.with_user(self.integration)
        self.assertTrue(
            contact.hl_update_contact(
                buyer_id=self.company.id,
                name="New Name",
                phone="+45 1234",
                function="CEO",
                **idem(),
            )
        )
        self.contact.invalidate_recordset()
        self.assertEqual(self.contact.name, "New Name")
        self.assertEqual(self.contact.phone, "+45 1234")
        self.assertEqual(self.contact.function, "CEO")

    def test_only_given_fields_are_written(self):
        self.contact.write({"phone": "111", "function": "Buyer"})
        self.contact.with_user(self.integration).hl_update_contact(
            buyer_id=self.company.id, name="Only Name", **idem()
        )
        self.contact.invalidate_recordset()
        self.assertEqual((self.contact.phone, self.contact.function), ("111", "Buyer"))

    def test_email_is_unchanged_and_cannot_be_passed(self):
        self.contact.with_user(self.integration).hl_update_contact(
            buyer_id=self.company.id, name="X", **idem()
        )
        self.contact.invalidate_recordset()
        self.assertEqual(self.contact.email, "contact@hl-buyer.example")
        with self.assertRaises(TypeError):
            self.contact.with_user(self.integration).hl_update_contact(
                buyer_id=self.company.id, email="evil@example.com", **idem()
            )

    def test_no_field_given_is_rejected(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.contact.with_user(self.integration).hl_update_contact(
                buyer_id=self.company.id, **idem()
            )

    def test_company_partner_is_refused(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.company.with_user(self.integration).hl_update_contact(
                buyer_id=self.company.id, name="Renamed Co", **idem()
            )
        self.company.invalidate_recordset()
        self.assertEqual(self.company.name, "HL Buyer GmbH")

    def test_user_without_salesman_group_is_refused(self):
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.contact.with_user(self.plain).hl_update_contact(
                buyer_id=self.company.id, name="Nope", **idem()
            )
        self.contact.invalidate_recordset()
        self.assertEqual(self.contact.name, "HL Contact")

    def test_other_buyers_contact_is_refused_and_not_written(self):
        other = self.env["res.partner"].create({"name": "HL Other Buyer", "is_company": True})
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.contact.with_user(self.integration).hl_update_contact(
                buyer_id=other.id, name="Hijacked", **idem()
            )
        self.contact.invalidate_recordset()
        self.assertEqual(self.contact.name, "HL Contact")

    def test_missing_buyer_id_is_refused_and_not_written(self):
        with self.assertRaises(TypeError), self.cr.savepoint():
            self.contact.with_user(self.integration).hl_update_contact(name="Hijacked", **idem())
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.contact.with_user(self.integration).hl_update_contact(
                buyer_id=False, name="Hijacked", **idem()
            )
        self.contact.invalidate_recordset()
        self.assertEqual(self.contact.name, "HL Contact")

    def test_buyer_id_of_the_contact_itself_is_not_the_buyer(self):
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.contact.with_user(self.integration).hl_update_contact(
                buyer_id=self.contact.id, name="Self", **idem()
            )
        self.contact.invalidate_recordset()
        self.assertEqual(self.contact.name, "HL Contact")


@tagged("post_install", "-at_install")
class TestCreateReturn(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env["res.partner"].create({"name": "HL Return Buyer", "is_company": True})
        cls.contact = env["res.partner"].create(
            {"name": "HL Return Contact", "parent_id": cls.company.id, "type": "contact"}
        )
        cls.product = env["product.product"].create(
            {
                "name": "HL Storable Widget",
                "default_code": "HL-RET-1",
                "type": "consu",
                "is_storable": True,
                "list_price": 10.0,
            }
        )
        warehouse = env["stock.warehouse"].search([("company_id", "=", env.company.id)], limit=1)
        env["stock.quant"]._update_available_quantity(cls.product, warehouse.lot_stock_id, 100.0)
        cls.integration = new_test_user(cls.env, login="hl_return_it", groups=INTEGRATION_GROUPS)
        cls.plain = new_test_user(cls.env, login="hl_return_plain", groups="base.group_user")

    def _order(self, qty=10.0):
        order = self.env["sale.order"].create(
            {
                "partner_id": self.contact.id,
                "order_line": [(0, 0, {"product_id": self.product.id, "product_uom_qty": qty})],
            }
        )
        order.action_confirm()
        return order

    def _deliver(self, order):
        picking = order.picking_ids.filtered(lambda p: p.picking_type_code == "outgoing")
        picking.action_assign()
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.with_context(skip_backorder=True, skip_sms=True).button_validate()
        self.assertEqual(picking.state, "done")
        return picking

    def _version(self, order):
        order.invalidate_recordset(["x_hl_version"])
        return order.x_hl_version

    def test_return_on_delivered_order(self):
        order = self._order(10.0)
        self._deliver(order)
        before = self._version(order)
        res = order.with_user(self.integration).hl_create_return(
            [{"sku": "HL-RET-1", "qty": 4.0}], "damaged", buyer_id=self.company.id, **idem()
        )
        self.assertEqual(set(res), {"picking_id", "name", "state"})
        ret = self.env["stock.picking"].browse(res["picking_id"])
        self.assertEqual(ret.picking_type_code, "incoming")
        self.assertEqual(ret.name, res["name"])
        self.assertEqual(ret.state, res["state"])
        self.assertEqual(sum(ret.move_ids.mapped("product_uom_qty")), 4.0)
        self.assertEqual(ret.move_ids.product_id, self.product)
        self.assertEqual(self._version(order), before + 1)

    def test_qty_above_delivered_is_rejected(self):
        order = self._order(10.0)
        self._deliver(order)
        before = self._version(order)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            order.with_user(self.integration).hl_create_return(
                [{"sku": "HL-RET-1", "qty": 11.0}], "damaged", buyer_id=self.company.id, **idem()
            )
        self.assertEqual(self._version(order), before)

    def test_unknown_sku_is_rejected(self):
        order = self._order(10.0)
        self._deliver(order)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            order.with_user(self.integration).hl_create_return(
                [{"sku": "NOPE", "qty": 1.0}], "damaged", buyer_id=self.company.id, **idem()
            )

    def test_no_done_picking_is_rejected(self):
        order = self._order(10.0)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            order.with_user(self.integration).hl_create_return(
                [{"sku": "HL-RET-1", "qty": 1.0}], "damaged", buyer_id=self.company.id, **idem()
            )

    def test_user_without_salesman_group_is_refused(self):
        order = self._order(10.0)
        self._deliver(order)
        with self.assertRaises(AccessError), self.cr.savepoint():
            order.with_user(self.plain).hl_create_return(
                [{"sku": "HL-RET-1", "qty": 1.0}], "damaged", buyer_id=self.company.id, **idem()
            )

    def test_other_buyers_order_is_refused_and_nothing_is_written(self):
        order = self._order(10.0)
        self._deliver(order)
        other = self.env["res.partner"].create({"name": "HL Other Buyer", "is_company": True})
        before = self._version(order)
        pickings = self.env["stock.picking"].search_count([("picking_type_code", "=", "incoming")])
        with self.assertRaises(AccessError), self.cr.savepoint():
            order.with_user(self.integration).hl_create_return(
                [{"sku": "HL-RET-1", "qty": 1.0}], "damaged", buyer_id=other.id, **idem()
            )
        self.assertEqual(self._version(order), before)
        self.assertEqual(
            self.env["stock.picking"].search_count([("picking_type_code", "=", "incoming")]),
            pickings,
        )

    def test_missing_buyer_id_is_refused_and_nothing_is_written(self):
        order = self._order(10.0)
        self._deliver(order)
        before = self._version(order)
        with self.assertRaises(TypeError), self.cr.savepoint():
            order.with_user(self.integration).hl_create_return(
                [{"sku": "HL-RET-1", "qty": 1.0}], "damaged", **idem()
            )
        with self.assertRaises(AccessError), self.cr.savepoint():
            order.with_user(self.integration).hl_create_return(
                [{"sku": "HL-RET-1", "qty": 1.0}], "damaged", buyer_id=False, **idem()
            )
        self.assertEqual(self._version(order), before)

    def test_contact_id_is_not_accepted_as_the_buyer(self):
        order = self._order(10.0)
        self._deliver(order)
        with self.assertRaises(AccessError), self.cr.savepoint():
            order.with_user(self.integration).hl_create_return(
                [{"sku": "HL-RET-1", "qty": 1.0}], "damaged", buyer_id=self.contact.id, **idem()
            )

    # Cumulative rule: already returned (any non-cancelled earlier return) + new request must
    # never exceed the total delivered over the order's done outgoing pickings, per SKU.
    def _returns(self, order):
        order.invalidate_recordset(["picking_ids"])
        return order.picking_ids.filtered(lambda p: p.picking_type_code == "incoming")

    def _return(self, order, qty):
        return order.with_user(self.integration).hl_create_return(
            [{"sku": "HL-RET-1", "qty": qty}], "damaged", buyer_id=self.company.id, **idem()
        )

    def test_second_return_that_together_exceeds_delivered_is_refused(self):
        order = self._order(10.0)
        self._deliver(order)
        self._return(order, 6.0)
        before = self._version(order)
        returns = self._returns(order)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._return(order, 5.0)
        self.assertEqual(self._returns(order), returns)
        self.assertEqual(self._version(order), before)

    def test_two_returns_within_delivered_both_succeed(self):
        order = self._order(10.0)
        self._deliver(order)
        first = self._return(order, 6.0)
        before = self._version(order)
        second = self._return(order, 4.0)
        self.assertNotEqual(first["picking_id"], second["picking_id"])
        self.assertEqual(len(self._returns(order)), 2)
        self.assertEqual(self._version(order), before + 1)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._return(order, 1.0)

    def test_a_cancelled_earlier_return_does_not_count(self):
        order = self._order(10.0)
        self._deliver(order)
        first = self._return(order, 8.0)
        self.env["stock.picking"].browse(first["picking_id"]).action_cancel()
        second = self._return(order, 9.0)
        self.assertEqual(
            sum(
                self.env["stock.picking"]
                .browse(second["picking_id"])
                .move_ids.mapped("product_uom_qty")
            ),
            9.0,
        )


@tagged("post_install", "-at_install")
class TestRegisterDocumentSentRecipientIsExact(TransactionCase):
    """M3 gate round 1 (BLOCKER-1): the recipient check must compare the address exactly
    (case-insensitively), never as an `=ilike` pattern. `%`, `_` and backslash are literals."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env["res.partner"].create({"name": "HL Doc Buyer", "is_company": True})
        cls.contact = env["res.partner"].create(
            {
                "name": "HL Doc Contact",
                "parent_id": cls.company.id,
                "type": "contact",
                "email": "anna.berg@hl-doc.example",
                "x_support_verified": True,
            }
        )
        cls.underscore = env["res.partner"].create(
            {
                "name": "HL Doc Underscore",
                "parent_id": cls.company.id,
                "type": "contact",
                "email": "lars_holm@hl-doc.example",
                "x_support_verified": True,
            }
        )
        product = env["product.product"].create(
            {"name": "HL Doc Widget", "default_code": "HL-DOC-1", "list_price": 10.0}
        )
        cls.order = env["sale.order"].create(
            {
                "partner_id": cls.contact.id,
                "order_line": [(0, 0, {"product_id": product.id, "product_uom_qty": 1.0})],
            }
        )
        cls.order.action_confirm()
        cls.integration = new_test_user(cls.env, login="hl_doc_it", groups=INTEGRATION_GROUPS)

    def _send(self, to_email):
        doc = self.env["harborline.trade.document"].create(
            {"name": f"CI-{uuid.uuid4().hex[:8]}", "order_id": self.order.id, "doc_type": "CI"}
        )
        return doc, self.order.with_user(self.integration).hl_register_document_sent(
            buyer_id=self.company.id,
            doc_id=doc.id,
            to_email=to_email,
            sent_at="2026-12-01 10:00:00",
            **idem(),
        )

    def test_exact_address_in_any_case_is_accepted(self):
        for address in ("anna.berg@hl-doc.example", "  ANNA.Berg@HL-DOC.example "):
            _doc, result = self._send(address)
            self.assertEqual(result["sent_to"], "anna.berg@hl-doc.example")

    def test_wildcard_addresses_are_refused(self):
        for address in (
            "anna_berg@hl-doc.example",
            "%@hl-doc.example",
            "anna.berg@%",
            "%",
            "_",
            "anna.berg@hl-doc.exampl_",
            "anna.berg@hl-doc.example\\",
            "anna\\.berg@hl-doc.example",
        ):
            with self.subTest(address=address):
                doc = self.env["harborline.trade.document"].create(
                    {
                        "name": f"CI-{uuid.uuid4().hex[:8]}",
                        "order_id": self.order.id,
                        "doc_type": "CI",
                    }
                )
                with self.assertRaises(ValidationError), self.cr.savepoint():
                    self.order.with_user(self.integration).hl_register_document_sent(
                        buyer_id=self.company.id,
                        doc_id=doc.id,
                        to_email=address,
                        sent_at="2026-12-01 10:00:00",
                        **idem(),
                    )
                self.assertFalse(doc.sent_to)

    def test_an_underscore_in_the_real_address_matches_only_itself(self):
        _doc, result = self._send("lars_holm@hl-doc.example")
        self.assertEqual(result["sent_to"], "lars_holm@hl-doc.example")
        for address in ("lars.holm@hl-doc.example", "larsXholm@hl-doc.example"):
            with (
                self.subTest(address=address),
                self.assertRaises(ValidationError),
                self.cr.savepoint(),
            ):
                self._send(address)
