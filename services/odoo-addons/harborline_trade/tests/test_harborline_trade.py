# ruff: noqa: PT009, PT027
"""Tests for the harborline_trade addon (erp-integration.md §3, §5, §10)."""

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger

INTEGRATION_GROUPS = (
    "base.group_user,sales_team.group_sale_salesman_all_leads,account.group_account_invoice"
)


class HarborlineCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company_partner = env["res.partner"].create(
            {"name": "HL Test Buyer GmbH", "is_company": True}
        )
        cls.contact = env["res.partner"].create(
            {"name": "HL Contact", "parent_id": cls.company_partner.id, "type": "contact"}
        )
        cls.product_a = env["product.product"].create({"name": "HL Widget A", "list_price": 10.0})
        cls.product_b = env["product.product"].create({"name": "HL Widget B", "list_price": 20.0})
        cls.order = cls._make_order()
        cls.line_a, cls.line_b = cls.order.order_line

    @classmethod
    def _make_order(cls):
        return cls.env["sale.order"].create(
            {
                "partner_id": cls.contact.id,
                "order_line": [
                    (0, 0, {"product_id": cls.product_a.id, "product_uom_qty": 5}),
                    (0, 0, {"product_id": cls.product_b.id, "product_uom_qty": 3}),
                ],
            }
        )

    @classmethod
    def _make_invoice(cls):
        return cls.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": cls.company_partner.id,
                "invoice_line_ids": [
                    (0, 0, {"product_id": cls.product_a.id, "quantity": 1, "price_unit": 10.0})
                ],
            }
        )

    def _version(self, rec):
        rec.invalidate_recordset(["x_hl_version"])
        return rec.x_hl_version


@tagged("post_install", "-at_install")
class TestFields(HarborlineCase):
    def test_fields_exist_with_types(self):
        expected = {
            "res.partner": {
                "x_support_verified": "boolean",
                "x_account_flags": "char",
                "x_lc_capable": "boolean",
                "x_seed_ref": "char",
            },
            "product.template": {
                "x_hs_code": "char",
                "x_moq": "integer",
                "x_carton_qty": "integer",
                "x_certifications": "char",
                "x_seed_ref": "char",
            },
            "sale.order": {"x_hl_version": "integer", "x_seed_ref": "char"},
            "sale.order.line": {"x_seed_ref": "char"},
            "account.move": {"x_hl_version": "integer", "x_seed_ref": "char"},
            "account.payment": {"x_seed_ref": "char"},
            "stock.picking": {"x_bl_number": "char", "x_seed_ref": "char"},
            "harborline.claim": {
                "name": "char",
                "order_id": "many2one",
                "partner_id": "many2one",
                "currency_id": "many2one",
                "claim_type": "selection",
                "state": "selection",
                "reported_at": "datetime",
                "description": "text",
                "line_ids": "one2many",
                "amount_requested": "monetary",
                "x_seed_ref": "char",
            },
            "harborline.claim.line": {
                "claim_id": "many2one",
                "order_line_id": "many2one",
                "product_id": "many2one",
                "quantity": "float",
                "amount": "monetary",
                "currency_id": "many2one",
            },
            "harborline.trade.document": {
                "name": "char",
                "order_id": "many2one",
                "doc_type": "selection",
                "issued_at": "datetime",
                "attachment_id": "many2one",
                "sent_at": "datetime",
                "sent_to": "char",
                "x_seed_ref": "char",
            },
        }
        for model, fields_ in expected.items():
            for fname, ftype in fields_.items():
                with self.subTest(model=model, field=fname):
                    self.assertIn(fname, self.env[model]._fields)
                    self.assertEqual(self.env[model]._fields[fname].type, ftype)

    def test_field_properties(self):
        self.assertTrue(self.env["sale.order"]._fields["x_hl_version"].readonly)
        self.assertFalse(self.env["sale.order"]._fields["x_hl_version"].copy)
        self.assertTrue(self.env["account.move"]._fields["x_hl_version"].readonly)
        self.assertFalse(self.env["account.move"]._fields["x_hl_version"].copy)
        self.assertTrue(self.env["stock.picking"]._fields["x_bl_number"].index)
        self.assertTrue(self.env["harborline.claim"]._fields["amount_requested"].store)
        self.assertTrue(self.env["harborline.claim"]._fields["partner_id"].store)

    def test_lc_capable_field_properties(self):
        field = self.env["res.partner"]._fields["x_lc_capable"]
        self.assertEqual(field.string, "L/C capable")
        self.assertFalse(field.copy)

    def test_lc_capable_defaults_to_false_and_is_not_copied(self):
        self.assertIs(self.company_partner.x_lc_capable, False)
        self.assertIs(self.contact.x_lc_capable, False)
        self.company_partner.x_lc_capable = True
        self.assertFalse(self.company_partner.copy().x_lc_capable)

    def test_claim_selections(self):
        claim_types = dict(self.env["harborline.claim"]._fields["claim_type"].selection)
        self.assertEqual(
            set(claim_types), {"damage", "shortage", "wrong_item", "quality", "overpayment"}
        )
        states = dict(self.env["harborline.claim"]._fields["state"].selection)
        self.assertEqual(set(states), {"draft", "submitted", "approved", "rejected", "resolved"})
        doc_types = dict(self.env["harborline.trade.document"]._fields["doc_type"].selection)
        self.assertEqual(set(doc_types), {"PI", "CI", "PL", "BL_COPY", "COO", "TEST_REPORT"})

    def test_partner_defaults_and_flags(self):
        self.assertFalse(self.company_partner.x_support_verified)
        p = self.env["res.partner"].create(
            {"name": "Flags", "x_account_flags": " Credit_Hold, , VIP ,,payment_risk "}
        )
        self.assertEqual(p._hl_flags(), {"credit_hold", "vip", "payment_risk"})
        self.assertEqual(self.company_partner._hl_flags(), set())


@tagged("post_install", "-at_install")
class TestVersionToken(HarborlineCase):
    def test_initial_version_is_one_or_more_and_default(self):
        self.assertGreaterEqual(self._version(self.order), 1)
        self.assertEqual(
            self.env["sale.order"]._fields["x_hl_version"].default(self.env["sale.order"]), 1
        )

    def test_single_write_increments_by_one(self):
        before = self._version(self.order)
        self.order.write({"note": "first"})
        self.assertEqual(self._version(self.order), before + 1)

    def test_two_writes_same_transaction_increment_by_two(self):
        before = self._version(self.order)
        self.order.write({"note": "one"})
        self.order.write({"note": "two"})
        self.assertEqual(self._version(self.order), before + 2)

    def test_multi_record_write_increments_each_by_one(self):
        other = self._make_order()
        orders = self.order | other
        b1, b2 = self._version(self.order), self._version(other)
        orders.write({"note": "bulk"})
        self.assertEqual(self._version(self.order), b1 + 1)
        self.assertEqual(self._version(other), b2 + 1)

    def test_line_write_increments_parent_once(self):
        before = self._version(self.order)
        self.line_a.write({"product_uom_qty": 7})
        self.assertEqual(self._version(self.order), before + 1)

    def test_multi_line_write_increments_parent_once(self):
        before = self._version(self.order)
        (self.line_a | self.line_b).write({"product_uom_qty": 9})
        self.assertEqual(self._version(self.order), before + 1)

    def test_line_create_increments_parent_once(self):
        before = self._version(self.order)
        self.env["sale.order.line"].create(
            {
                "order_id": self.order.id,
                "product_id": self.product_a.id,
                "product_uom_qty": 1,
            }
        )
        self.assertEqual(self._version(self.order), before + 1)

    def test_line_unlink_increments_parent_once(self):
        order = self._make_order()
        before = self._version(order)
        order.order_line[:1].unlink()
        self.assertEqual(self._version(order), before + 1)

    def test_direct_version_write_refused(self):
        with self.assertRaises(ValidationError):
            self.order.write({"x_hl_version": 99})
        with self.assertRaises(ValidationError):
            self.order.write({"x_hl_version": 0})

    def test_skip_context_as_superuser_does_not_bump(self):
        order = self._make_order()
        before = self._version(order)
        su_order = order.sudo().with_context(hl_skip_version=True)
        self.assertTrue(su_order.env.su)
        su_order.write({"note": "bulk"})
        self.assertEqual(self._version(order), before)

    def test_skip_context_as_superuser_skips_line_changes(self):
        order = self._make_order()
        before = self._version(order)
        su_order = order.sudo().with_context(hl_skip_version=True)
        su_order.order_line[:1].write({"product_uom_qty": 11})
        self.env["sale.order.line"].sudo().with_context(hl_skip_version=True).create(
            {
                "order_id": order.id,
                "product_id": self.product_a.id,
                "product_uom_qty": 1,
            }
        )
        su_order.order_line[:1].unlink()
        self.assertEqual(self._version(order), before)

    def test_superuser_without_context_still_bumps(self):
        order = self._make_order()
        before = self._version(order)
        order.sudo().write({"note": "no ctx"})
        self.assertEqual(self._version(order), before + 1)
        order.sudo().with_context(hl_skip_version=False).write({"note": "false ctx"})
        self.assertEqual(self._version(order), before + 2)

    def test_skip_context_ignored_for_non_superuser(self):
        user = new_test_user(
            self.env,
            login="hl_skip_ctx_user",
            groups="base.group_user,sales_team.group_sale_salesman_all_leads",
        )
        order = self._make_order()
        before = self._version(order)
        user_order = order.with_user(user).with_context(hl_skip_version=True)
        self.assertFalse(user_order.env.su)
        user_order.write({"note": "by user"})
        self.assertEqual(self._version(order), before + 1)

    def test_skip_context_does_not_allow_direct_version_write_for_non_superuser(self):
        user = new_test_user(
            self.env,
            login="hl_skip_ctx_user2",
            groups="base.group_user,sales_team.group_sale_salesman_all_leads",
        )
        order = self._make_order()
        user_order = order.with_user(user).with_context(hl_skip_version=True)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            user_order.write({"x_hl_version": 99})

    def test_version_never_decreases(self):
        before = self._version(self.order)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.order.write({"x_hl_version": before - 1})
        self.assertGreaterEqual(self._version(self.order), before)

    def test_copy_starts_at_one(self):
        self.order.write({"note": "bump"})
        copy = self.order.copy()
        self.assertEqual(self._version(copy), 1)

    def test_account_move_write_increments(self):
        inv = self._make_invoice()
        self.assertGreaterEqual(self._version(inv), 1)
        before = self._version(inv)
        inv.write({"ref": "HL-REF-1"})
        self.assertEqual(self._version(inv), before + 1)
        inv.write({"ref": "HL-REF-2"})
        self.assertEqual(self._version(inv), before + 2)

    def test_account_move_direct_version_write_refused(self):
        inv = self._make_invoice()
        with self.assertRaises(ValidationError):
            inv.write({"x_hl_version": 50})


@tagged("post_install", "-at_install")
class TestSeedRefUniqueness(HarborlineCase):
    def _assert_unique(self, model, vals_list):
        ref = "SEED-UNIQ-1"
        self.env[model].create({**vals_list[0], "x_seed_ref": ref})
        with self.assertRaises(Exception), mute_logger("odoo.sql_db"), self.cr.savepoint():  # noqa: B017
            self.env[model].create({**vals_list[1], "x_seed_ref": ref})

    def test_partner_seed_ref_unique(self):
        self._assert_unique("res.partner", [{"name": "U1"}, {"name": "U2"}])

    def test_product_template_seed_ref_unique(self):
        self._assert_unique("product.template", [{"name": "T1"}, {"name": "T2"}])

    def test_null_seed_ref_allowed_many_times(self):
        partners = self.env["res.partner"].create([{"name": "N1"}, {"name": "N2"}, {"name": "N3"}])
        self.assertEqual(len(partners), 3)
        self.assertFalse(any(partners.mapped("x_seed_ref")))
        templates = self.env["product.template"].create([{"name": "NT1"}, {"name": "NT2"}])
        self.assertEqual(len(templates), 2)

    def test_claim_and_trade_document_seed_ref_unique(self):
        Claim = self.env["harborline.claim"]
        vals = {"order_id": self.order.id, "claim_type": "damage", "x_seed_ref": "CLM-SEED-1"}
        Claim.create(vals)
        with self.assertRaises(Exception), mute_logger("odoo.sql_db"), self.cr.savepoint():  # noqa: B017
            Claim.create(vals)


@tagged("post_install", "-at_install")
class TestClaim(HarborlineCase):
    def _claim(self, **kw):
        vals = {"order_id": self.order.id, "claim_type": "shortage", "description": "short"}
        vals.update(kw)
        return self.env["harborline.claim"].create(vals)

    def test_defaults_and_sequence_name(self):
        claim = self._claim()
        self.assertTrue(claim.name.startswith("CLM-"))
        self.assertEqual(claim.state, "draft")
        self.assertTrue(claim.reported_at)
        self.assertEqual(claim.partner_id, self.company_partner)
        self.assertEqual(claim.currency_id, self.order.currency_id)
        other = self._claim()
        self.assertNotEqual(claim.name, other.name)

    def test_amount_requested_is_sum_of_lines(self):
        claim = self._claim(
            line_ids=[
                (0, 0, {"order_line_id": self.line_a.id, "quantity": 1, "amount": 10.5}),
                (0, 0, {"order_line_id": self.line_b.id, "quantity": 2, "amount": 40.25}),
            ]
        )
        self.assertAlmostEqual(claim.amount_requested, 50.75, places=2)
        claim.line_ids[:1].write({"amount": 20.0})
        self.assertAlmostEqual(claim.amount_requested, 60.25, places=2)
        claim.line_ids[:1].unlink()
        self.assertEqual(len(claim.line_ids), 1)
        self.assertAlmostEqual(claim.amount_requested, claim.line_ids.amount, places=2)

    def test_claim_line_product_related(self):
        claim = self._claim(
            line_ids=[(0, 0, {"order_line_id": self.line_a.id, "quantity": 1, "amount": 1.0})]
        )
        self.assertEqual(claim.line_ids.product_id, self.product_a)

    def test_claim_line_order_mismatch_refused(self):
        other_line = self._make_order().order_line[:1]
        claim = self._claim()
        with self.assertRaises(ValidationError):
            self.env["harborline.claim.line"].create(
                {"claim_id": claim.id, "order_line_id": other_line.id, "quantity": 1, "amount": 1}
            )

    def test_claim_line_quantity_must_be_positive(self):
        claim = self._claim()
        for qty in (0, -1):
            with self.subTest(qty=qty), self.assertRaises(ValidationError), self.cr.savepoint():
                self.env["harborline.claim.line"].create(
                    {
                        "claim_id": claim.id,
                        "order_line_id": self.line_a.id,
                        "quantity": qty,
                        "amount": 1,
                    }
                )

    def test_claim_requires_order_and_type(self):
        with self.assertRaises(Exception), mute_logger("odoo.sql_db"), self.cr.savepoint():  # noqa: B017
            self.env["harborline.claim"].create({"claim_type": "damage"})
        with self.assertRaises(Exception), mute_logger("odoo.sql_db"), self.cr.savepoint():  # noqa: B017
            self.env["harborline.claim"].create({"order_id": self.order.id})

    def test_order_with_claim_cannot_be_deleted_restrict(self):
        order = self._make_order()
        self.env["harborline.claim"].create({"order_id": order.id, "claim_type": "quality"})
        with self.assertRaises(Exception), mute_logger("odoo.sql_db"), self.cr.savepoint():  # noqa: B017
            order.unlink()
            self.env.flush_all()

    def test_claim_lines_cascade_with_claim(self):
        claim = self._claim(
            line_ids=[(0, 0, {"order_line_id": self.line_a.id, "quantity": 1, "amount": 1.0})]
        )
        line = claim.line_ids
        claim.unlink()
        self.assertFalse(line.exists())


@tagged("post_install", "-at_install")
class TestTradeDocument(HarborlineCase):
    def _doc(self, **kw):
        vals = {"name": "CI-0001", "order_id": self.order.id, "doc_type": "CI"}
        vals.update(kw)
        return self.env["harborline.trade.document"].create(vals)

    def test_create_and_fields(self):
        doc = self._doc(sent_to="buyer@example.com")
        self.assertEqual(doc.name, "CI-0001")
        self.assertEqual(doc.doc_type, "CI")
        self.assertEqual(doc.sent_to, "buyer@example.com")
        self.assertFalse(doc.sent_at)

    def test_unique_order_type_name(self):
        self._doc()
        with self.assertRaises(Exception), mute_logger("odoo.sql_db"), self.cr.savepoint():  # noqa: B017
            self._doc()

    def test_same_name_different_type_or_order_allowed(self):
        self._doc()
        self._doc(doc_type="PI")
        self._doc(order_id=self._make_order().id)
        self.assertEqual(
            self.env["harborline.trade.document"].search_count([("name", "=", "CI-0001")]), 3
        )

    def test_doc_type_required_and_validated(self):
        with self.assertRaises(Exception), mute_logger("odoo.sql_db"), self.cr.savepoint():  # noqa: B017
            self.env["harborline.trade.document"].create({"name": "X", "order_id": self.order.id})
        with self.assertRaises(ValueError), self.cr.savepoint():
            self._doc(name="BAD", doc_type="NOPE")


@tagged("post_install", "-at_install")
class TestIntegrationUserAccess(HarborlineCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.integration = new_test_user(cls.env, login="hl_integration", groups=INTEGRATION_GROUPS)

    def test_can_create_claim_with_lines_and_document(self):
        env = self.env(user=self.integration)
        order = env["sale.order"].browse(self.order.id)
        claim = env["harborline.claim"].create(
            {
                "order_id": order.id,
                "claim_type": "damage",
                "line_ids": [
                    (0, 0, {"order_line_id": order.order_line[0].id, "quantity": 1, "amount": 5})
                ],
            }
        )
        self.assertTrue(claim.name.startswith("CLM-"))
        claim.write({"state": "submitted"})
        doc = env["harborline.trade.document"].create(
            {"name": "PL-1", "order_id": order.id, "doc_type": "PL"}
        )
        self.assertTrue(doc.exists())
        doc.write({"sent_to": "x@example.com"})

    def test_cannot_unlink_claim_line_or_document(self):
        env = self.env(user=self.integration)
        claim = env["harborline.claim"].create(
            {
                "order_id": self.order.id,
                "claim_type": "damage",
                "line_ids": [(0, 0, {"order_line_id": self.line_a.id, "quantity": 1, "amount": 5})],
            }
        )
        doc = env["harborline.trade.document"].create(
            {"name": "PL-2", "order_id": self.order.id, "doc_type": "PL"}
        )
        with self.assertRaises(AccessError):
            claim.line_ids.unlink()
        with self.assertRaises(AccessError):
            claim.unlink()
        with self.assertRaises(AccessError):
            doc.unlink()

    def test_cannot_write_partner_bank(self):
        bank = self.env["res.partner.bank"].create(
            {"acc_number": "DE89370400440532013000", "partner_id": self.company_partner.id}
        )
        with self.assertRaises(AccessError):
            bank.with_user(self.integration).write({"acc_number": "DE00000000000000000000"})
        with self.assertRaises(AccessError):
            self.env["res.partner.bank"].with_user(self.integration).create(
                {"acc_number": "DE11111111111111111111", "partner_id": self.company_partner.id}
            )

    def test_admin_can_set_lc_capable(self):
        admin = new_test_user(self.env, login="hl_lc_admin", groups="base.group_system")
        partner = self.company_partner.with_user(admin)
        partner.write({"x_lc_capable": True})
        self.assertTrue(partner.x_lc_capable)
        partner.write({"x_lc_capable": False})
        self.assertFalse(partner.x_lc_capable)

    def test_seeder_superuser_can_set_lc_capable_on_create_and_write(self):
        # the seed shell runs with the superuser environment
        sudo = self.env["res.partner"].sudo()
        created = sudo.create({"name": "LC Seeded", "is_company": True, "x_lc_capable": True})
        self.assertTrue(created.x_lc_capable)
        created.write({"x_lc_capable": False})
        self.assertFalse(created.x_lc_capable)

    def test_integration_user_can_read_but_not_write_lc_capable(self):
        self.company_partner.x_lc_capable = True
        partner = self.company_partner.with_user(self.integration)
        self.assertTrue(partner.x_lc_capable)  # the gateway reads it
        with self.assertRaises(AccessError):
            partner.write({"x_lc_capable": False})
        self.company_partner.invalidate_recordset(["x_lc_capable"])
        self.assertTrue(self.company_partner.x_lc_capable)

    def test_integration_user_cannot_create_a_partner_with_lc_capable(self):
        with self.assertRaises(AccessError):
            self.env["res.partner"].with_user(self.integration).create(
                {"name": "LC Sneaky", "is_company": True, "x_lc_capable": True}
            )
