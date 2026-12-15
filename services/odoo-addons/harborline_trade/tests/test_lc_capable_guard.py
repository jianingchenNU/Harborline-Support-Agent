# ruff: noqa: PT009, PT027
"""x_lc_capable guard: no bypass through create defaults or ir.default (M2.0d)."""

import uuid

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from .test_gateway_helpers import INTEGRATION_GROUPS

MANAGER_GROUPS = "base.group_user,base.group_partner_manager"
ADMIN_GROUPS = "base.group_system,base.group_partner_manager"


def _name(prefix="LC Guard"):
    return f"{prefix} {uuid.uuid4().hex}"


class LcGuardCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manager = new_test_user(cls.env, login="hl_lcg_manager", groups=MANAGER_GROUPS)
        cls.admin = new_test_user(cls.env, login="hl_lcg_admin", groups=ADMIN_GROUPS)
        cls.integration = new_test_user(cls.env, login="hl_lcg_it", groups=INTEGRATION_GROUPS)
        cls.lc_field = cls.env["ir.model.fields"]._get("res.partner", "x_lc_capable")
        cls.other_field = cls.env["ir.model.fields"]._get("res.partner", "comment")

    def _partners(self, name):
        return (
            self.env["res.partner"]
            .sudo()
            .with_context(active_test=False)
            .search([("name", "=", name)])
        )

    def _default_row(self, user, field=None, value="true"):
        return (
            self.env["ir.default"]
            .with_user(user)
            .create({"field_id": (field or self.lc_field).id, "json_value": value})
        )


@tagged("post_install", "-at_install")
class TestContextDefaultBypass(LcGuardCase):
    def test_manager_context_default_true_is_refused_and_creates_nothing(self):
        name = _name()
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env["res.partner"].with_user(self.manager).with_context(
                default_x_lc_capable=True
            ).create({"name": name})
        self.assertFalse(self._partners(name))

    def test_manager_context_default_true_on_batch_create_is_refused(self):
        names = [_name(), _name()]
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env["res.partner"].with_user(self.manager).with_context(
                default_x_lc_capable=True
            ).create([{"name": n} for n in names])
        for n in names:
            self.assertFalse(self._partners(n))

    def test_integration_user_context_default_true_is_refused(self):
        name = _name()
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env["res.partner"].with_user(self.integration).with_context(
                default_x_lc_capable=True
            ).create({"name": name, "is_company": True})
        self.assertFalse(self._partners(name))

    def test_superuser_may_create_with_context_default_true(self):
        partner = (
            self.env["res.partner"]
            .with_context(default_x_lc_capable=True)
            .create({"name": _name()})
        )
        self.assertIs(partner.x_lc_capable, True)

    def test_system_user_may_create_with_context_default_true(self):
        partner = (
            self.env["res.partner"]
            .with_user(self.admin)
            .with_context(default_x_lc_capable=True)
            .create({"name": _name()})
        )
        self.assertIs(partner.x_lc_capable, True)


@tagged("post_install", "-at_install")
class TestIrDefaultBypass(LcGuardCase):
    def test_manager_ir_default_set_is_refused(self):
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env["ir.default"].with_user(self.manager).set("res.partner", "x_lc_capable", True)
        self.assertFalse(
            self.env["ir.default"].sudo().search([("field_id", "=", self.lc_field.id)])
        )

    def test_manager_ir_default_create_is_refused(self):
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._default_row(self.manager)
        self.assertFalse(
            self.env["ir.default"].sudo().search([("field_id", "=", self.lc_field.id)])
        )

    def test_integration_user_ir_default_set_is_refused(self):
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env["ir.default"].with_user(self.integration).set(
                "res.partner", "x_lc_capable", True
            )

    def test_manager_cannot_repoint_an_existing_default_to_the_field(self):
        row = self._default_row(self.admin, field=self.other_field, value='"note"')
        with self.assertRaises(AccessError), self.cr.savepoint():
            row.with_user(self.manager).write({"field_id": self.lc_field.id, "json_value": "true"})
        self.assertEqual(row.sudo().field_id, self.other_field)

    def test_manager_cannot_change_value_of_an_existing_lc_default(self):
        row = self._default_row(self.admin)
        with self.assertRaises(AccessError), self.cr.savepoint():
            row.with_user(self.manager).write({"json_value": "false"})
        self.assertEqual(row.sudo().json_value, "true")

    def test_manager_cannot_set_value_through_set_when_an_lc_default_exists(self):
        self._default_row(self.admin)
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env["ir.default"].with_user(self.manager).set("res.partner", "x_lc_capable", False)

    def test_manager_still_sets_defaults_for_other_fields(self):
        row = self._default_row(self.manager, field=self.other_field, value='"hello"')
        self.assertTrue(row.exists())

    def test_admin_may_set_the_default(self):
        self.env["ir.default"].with_user(self.admin).set("res.partner", "x_lc_capable", True)
        row = self.env["ir.default"].sudo().search([("field_id", "=", self.lc_field.id)])
        self.assertEqual(len(row), 1)

    def test_admin_may_create_the_default_row(self):
        row = self._default_row(self.admin)
        self.assertTrue(row.exists())


@tagged("post_install", "-at_install")
class TestStoredDefaultIsCaughtAfterCreate(LcGuardCase):
    def test_manager_create_under_admin_stored_default_is_refused(self):
        self._default_row(self.admin)
        name = _name()
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env["res.partner"].with_user(self.manager).create({"name": name})
        self.assertFalse(self._partners(name))

    def test_manager_explicit_false_under_stored_true_default_is_allowed(self):
        self._default_row(self.admin)
        partner = (
            self.env["res.partner"]
            .with_user(self.manager)
            .create({"name": _name(), "x_lc_capable": False})
        )
        self.assertIs(partner.sudo().x_lc_capable, False)

    def test_admin_create_under_stored_default_gets_true(self):
        self._default_row(self.admin)
        partner = self.env["res.partner"].with_user(self.admin).create({"name": _name()})
        self.assertIs(partner.x_lc_capable, True)


@tagged("post_install", "-at_install")
class TestExplicitValsRegression(LcGuardCase):
    def test_manager_create_with_explicit_true_is_refused(self):
        name = _name()
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env["res.partner"].with_user(self.manager).create(
                {"name": name, "x_lc_capable": True}
            )
        self.assertFalse(self._partners(name))

    def test_manager_write_true_is_refused(self):
        partner = self.env["res.partner"].with_user(self.manager).create({"name": _name()})
        with self.assertRaises(AccessError), self.cr.savepoint():
            partner.write({"x_lc_capable": True})
        self.assertIs(partner.sudo().x_lc_capable, False)

    def test_manager_write_false_on_true_partner_is_refused(self):
        partner = self.env["res.partner"].create({"name": _name(), "x_lc_capable": True})
        with self.assertRaises(AccessError), self.cr.savepoint():
            partner.with_user(self.manager).write({"x_lc_capable": False})
        self.assertIs(partner.x_lc_capable, True)


@tagged("post_install", "-at_install")
class TestNoFalsePositives(LcGuardCase):
    def test_manager_creates_and_writes_partners_normally(self):
        partner = self.env["res.partner"].with_user(self.manager).create({"name": _name()})
        self.assertIs(partner.sudo().x_lc_capable, False)
        partner.write({"name": _name(), "comment": "ok"})
        self.assertIn("ok", partner.comment)
        self.assertIs(partner.sudo().x_lc_capable, False)

    def test_manager_create_with_context_default_false_is_allowed(self):
        partner = (
            self.env["res.partner"]
            .with_user(self.manager)
            .with_context(default_x_lc_capable=False)
            .create({"name": _name()})
        )
        self.assertIs(partner.sudo().x_lc_capable, False)

    def test_manager_batch_create_is_allowed(self):
        partners = (
            self.env["res.partner"]
            .with_user(self.manager)
            .create([{"name": _name()}, {"name": _name(), "is_company": True}])
        )
        self.assertEqual(len(partners), 2)
        self.assertFalse(any(partners.sudo().mapped("x_lc_capable")))

    def test_integration_user_creates_partner_normally(self):
        partner = (
            self.env["res.partner"]
            .with_user(self.integration)
            .create({"name": _name(), "is_company": True})
        )
        self.assertIs(partner.sudo().x_lc_capable, False)
