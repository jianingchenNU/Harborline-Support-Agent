# ruff: noqa: PT009, PT027
"""Tests for the idempotency ledger `harborline.idempotency.log` (erp-integration.md §3, §9).

The ledger is append-only: the addon inserts a row in the same transaction as the business
write (so both commit or roll back together); nobody may write or unlink rows. `_hl_run` is the
primitive every gateway write helper goes through.
"""

import json
import uuid

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger
from psycopg2 import Error as PgError
from psycopg2 import IntegrityError

from .test_gateway_helpers import INTEGRATION_GROUPS

LOG = "harborline.idempotency.log"
HASH_A = "a" * 64
HASH_B = "b" * 64


def new_key():
    return f"t-{uuid.uuid4().hex}"


class _Boom(Exception):
    pass


@tagged("post_install", "-at_install")
class TestIdempotencyLogRun(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.log = cls.env[LOG]
        cls.partner = cls.env["res.partner"].create({"name": "HL Ledger Partner"})

    def _run(self, key, payload_hash=HASH_A, fn=None, operation="test_op", log=None):
        calls = []

        def default_fn():
            calls.append(1)
            return [self.partner.id], {"partner_id": self.partner.id, "n": len(calls)}

        def counted():
            calls.append(1)
            return fn()

        result = (log or self.log)._hl_run(
            key=key,
            payload_hash=payload_hash,
            operation=operation,
            res_model="res.partner",
            fn=counted if fn else default_fn,
        )
        return result, calls

    def _rows(self, key):
        return self.log.sudo().search([("key", "=", key)])

    # --- model shape ----------------------------------------------------------------------
    def test_fields(self):
        fields = self.log._fields
        for name in (
            "key",
            "operation",
            "res_model",
            "res_ids",
            "payload_hash",
            "result",
            "create_date",
        ):
            self.assertIn(name, fields)
        self.assertTrue(fields["key"].required)

    def test_key_is_unique_in_the_database(self):
        key = new_key()
        vals = {
            "key": key,
            "operation": "x",
            "res_model": "res.partner",
            "res_ids": "[]",
            "payload_hash": HASH_A,
            "result": "{}",
        }
        self.log.sudo().create(vals)
        with self.assertRaises(IntegrityError), self.cr.savepoint(), mute_logger("odoo.sql_db"):
            self.log.sudo().create(vals)

    # --- _hl_run --------------------------------------------------------------------------
    def test_new_key_runs_fn_once_and_stores_a_row(self):
        key = new_key()
        result, calls = self._run(key)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result, {"partner_id": self.partner.id, "n": 1})
        row = self._rows(key)
        self.assertEqual(len(row), 1)
        self.assertEqual(row.operation, "test_op")
        self.assertEqual(row.res_model, "res.partner")
        self.assertEqual(json.loads(row.res_ids), [self.partner.id])
        self.assertEqual(row.payload_hash, HASH_A)
        self.assertEqual(json.loads(row.result), {"partner_id": self.partner.id, "n": 1})
        self.assertTrue(row.create_date)

    def test_same_key_and_hash_returns_the_stored_result_without_calling_fn(self):
        key = new_key()
        first, _ = self._run(key)
        again, calls = self._run(key)
        self.assertEqual(calls, [])
        self.assertEqual(again, first)
        self.assertEqual(again["n"], 1)  # the stored dict, not a fresh run
        self.assertEqual(len(self._rows(key)), 1)

    def test_same_key_with_a_different_hash_is_a_reuse_error(self):
        key = new_key()
        self._run(key, HASH_A)
        with self.assertRaises(ValidationError) as ctx, self.cr.savepoint():
            self._run(key, HASH_B)
        self.assertIn("idempotency_key_reuse", str(ctx.exception))
        self.assertEqual(len(self._rows(key)), 1)
        self.assertEqual(self._rows(key).payload_hash, HASH_A)

    def test_reuse_error_does_not_call_fn(self):
        key = new_key()
        self._run(key, HASH_A)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._run(key, HASH_B)
        # fn is not called on a reuse: the stored result is still the first run's
        self.assertEqual(json.loads(self._rows(key).result)["n"], 1)

    def test_different_keys_with_the_same_hash_are_independent_writes(self):
        first, _ = self._run(new_key(), HASH_A)
        second, calls = self._run(new_key(), HASH_A)
        self.assertEqual(len(calls), 1)
        self.assertEqual(first["n"], second["n"])  # each ran fn once

    def test_fn_raising_propagates_and_leaves_no_row(self):
        key = new_key()

        def boom():
            raise UserError("business rule failed")

        with self.assertRaises(UserError), self.cr.savepoint():
            self._run(key, fn=boom)
        self.assertFalse(self._rows(key))

    def test_fn_raising_rolls_back_its_own_business_write_and_leaves_no_row(self):
        key = new_key()
        partner = self.partner

        def write_then_boom():
            partner.write({"name": "changed inside fn"})
            raise _Boom("after the business write")

        with self.assertRaises(_Boom), self.cr.savepoint():
            self._run(key, fn=write_then_boom)
        partner.invalidate_recordset()
        self.assertEqual(partner.name, "HL Ledger Partner")
        self.assertFalse(self._rows(key))

    def test_a_later_failure_in_the_same_transaction_rolls_the_row_back_too(self):
        key = new_key()
        with self.assertRaises(_Boom), self.cr.savepoint():
            self._run(key)
            self.assertEqual(len(self._rows(key)), 1)  # visible inside the transaction
            raise _Boom("caller fails after the write")
        self.assertFalse(self._rows(key))  # the write and its ledger row roll back together

    def test_a_failed_attempt_does_not_burn_the_key(self):
        key = new_key()

        def boom():
            raise UserError("nope")

        with self.assertRaises(UserError), self.cr.savepoint():
            self._run(key, fn=boom)
        result, calls = self._run(key)  # same key, now succeeds and runs fn
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["partner_id"], self.partner.id)

    def test_the_stored_row_survives_later_edits_of_the_business_record(self):
        key = new_key()
        first, _ = self._run(key)
        row = self._rows(key)
        snapshot = (row.payload_hash, row.result, row.res_ids, row.operation)
        self.partner.write({"name": "edited later", "phone": "+45 1"})
        self.partner.write({"comment": "again"})
        again, calls = self._run(key)
        self.assertEqual(calls, [])
        self.assertEqual(again, first)
        row.invalidate_recordset()
        self.assertEqual((row.payload_hash, row.result, row.res_ids, row.operation), snapshot)

    # --- append-only ----------------------------------------------------------------------
    def _make_row(self):
        key = new_key()
        self._run(key)
        return self._rows(key)

    def test_write_is_refused_even_with_sudo(self):
        row = self._make_row()
        for target in (row, row.sudo()):
            with self.assertRaises(AccessError), self.cr.savepoint():
                target.write({"result": "{}"})
            with self.assertRaises(AccessError), self.cr.savepoint():
                target.write({"payload_hash": HASH_B})
        row.invalidate_recordset()
        self.assertEqual(row.payload_hash, HASH_A)

    def test_unlink_is_refused_even_with_sudo(self):
        row = self._make_row()
        for target in (row, row.sudo()):
            with self.assertRaises(AccessError), self.cr.savepoint():
                target.unlink()
        self.assertTrue(row.exists())

    def test_the_database_refuses_update_and_delete_too(self):
        row = self._make_row()
        table = self.log._table
        with self.assertRaises(PgError), self.cr.savepoint(), mute_logger("odoo.sql_db"):
            self.cr.execute(f"UPDATE {table} SET result = '{{}}' WHERE id = %s", [row.id])  # noqa: S608
        with self.assertRaises(PgError), self.cr.savepoint(), mute_logger("odoo.sql_db"):
            self.cr.execute(f"DELETE FROM {table} WHERE id = %s", [row.id])  # noqa: S608
        row.invalidate_recordset()
        self.assertTrue(row.exists())
        self.assertEqual(row.payload_hash, HASH_A)


@tagged("post_install", "-at_install")
class TestIdempotencyLogAccess(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.integration = new_test_user(cls.env, login="hl_ledger_it", groups=INTEGRATION_GROUPS)
        cls.plain = new_test_user(cls.env, login="hl_ledger_plain", groups="base.group_user")
        cls.partner = cls.env["res.partner"].create({"name": "HL Ledger ACL Partner"})
        cls.key = new_key()
        cls.env[LOG]._hl_run(
            key=cls.key,
            payload_hash=HASH_A,
            operation="test_op",
            res_model="res.partner",
            fn=lambda: ([cls.partner.id], {"ok": True}),
        )
        cls.row = cls.env[LOG].sudo().search([("key", "=", cls.key)])

    def test_no_acl_row_grants_create_write_or_unlink(self):
        access = self.env["ir.model.access"].sudo().search([("model_id.model", "=", LOG)])
        self.assertTrue(access, "the ledger needs ACL rows (read for the integration groups)")
        self.assertFalse(access.filtered("perm_create"))
        self.assertFalse(access.filtered("perm_write"))
        self.assertFalse(access.filtered("perm_unlink"))
        self.assertTrue(access.filtered("perm_read"))

    def test_integration_user_can_read(self):
        found = self.env[LOG].with_user(self.integration).search([("key", "=", self.key)])
        self.assertEqual(len(found), 1)
        self.assertEqual(found.operation, "test_op")
        self.assertEqual(json.loads(found.result), {"ok": True})

    def test_integration_user_cannot_create(self):
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env[LOG].with_user(self.integration).create(
                {
                    "key": new_key(),
                    "operation": "x",
                    "res_model": "res.partner",
                    "res_ids": "[]",
                    "payload_hash": HASH_A,
                    "result": "{}",
                }
            )

    def test_integration_user_cannot_write_or_unlink(self):
        row = self.row.with_user(self.integration)
        with self.assertRaises(AccessError), self.cr.savepoint():
            row.write({"result": "{}"})
        with self.assertRaises(AccessError), self.cr.savepoint():
            row.unlink()
        self.row.invalidate_recordset()
        self.assertEqual(self.row.payload_hash, HASH_A)

    def test_a_plain_internal_user_cannot_read_the_ledger(self):
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env[LOG].with_user(self.plain).search([("key", "=", self.key)])


@tagged("post_install", "-at_install")
class TestIdempotencyFieldsOnCreatedRecords(TransactionCase):
    """`x_hl_idempotency_key` is stamped on records the helpers create (traceability only; the
    ledger is the source of truth), so it must never be copied onto a duplicate record."""

    def test_the_field_exists_and_is_not_copied(self):
        for model in ("harborline.claim", "account.move", "account.payment", "stock.picking"):
            field = self.env[model]._fields.get("x_hl_idempotency_key")
            self.assertIsNotNone(field, f"{model}.x_hl_idempotency_key missing")
            self.assertEqual(field.type, "char", model)
            self.assertFalse(field.copy, model)


@tagged("post_install", "-at_install")
class TestCreateReturnIsIdempotent(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env["res.partner"].create(
            {"name": "HL Idem Return Buyer", "is_company": True}
        )
        cls.contact = env["res.partner"].create(
            {"name": "HL Idem Contact", "parent_id": cls.company.id, "type": "contact"}
        )
        cls.product = env["product.product"].create(
            {
                "name": "HL Idem Widget",
                "default_code": "HL-IDEM-1",
                "type": "consu",
                "is_storable": True,
                "list_price": 10.0,
            }
        )
        warehouse = env["stock.warehouse"].search([("company_id", "=", env.company.id)], limit=1)
        env["stock.quant"]._update_available_quantity(cls.product, warehouse.lot_stock_id, 100.0)
        cls.integration = new_test_user(cls.env, login="hl_idem_ret_it", groups=INTEGRATION_GROUPS)

    def _delivered_order(self, qty=10.0):
        order = self.env["sale.order"].create(
            {
                "partner_id": self.contact.id,
                "order_line": [(0, 0, {"product_id": self.product.id, "product_uom_qty": qty})],
            }
        )
        order.action_confirm()
        picking = order.picking_ids.filtered(lambda p: p.picking_type_code == "outgoing")
        picking.action_assign()
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.with_context(skip_backorder=True, skip_sms=True).button_validate()
        self.assertEqual(picking.state, "done")
        return order

    def _returns(self, order):
        order.invalidate_recordset(["picking_ids"])
        return order.picking_ids.filtered(lambda p: p.picking_type_code == "incoming")

    def _call(self, order, key, payload_hash, qty=4.0):
        return order.with_user(self.integration).hl_create_return(
            [{"sku": "HL-IDEM-1", "qty": qty}],
            "damaged",
            buyer_id=self.company.id,
            idempotency_key=key,
            payload_hash=payload_hash,
        )

    def test_duplicate_call_creates_no_second_return_and_returns_the_same_dict(self):
        order = self._delivered_order()
        key = new_key()
        first = self._call(order, key, HASH_A)
        self.assertEqual(len(self._returns(order)), 1)
        order.invalidate_recordset(["x_hl_version"])
        version = order.x_hl_version
        again = self._call(order, key, HASH_A)
        self.assertEqual(again, first)
        self.assertEqual(len(self._returns(order)), 1)
        order.invalidate_recordset(["x_hl_version"])
        self.assertEqual(order.x_hl_version, version)  # the duplicate did not bump the version

    def test_duplicate_with_a_different_hash_is_a_reuse_error_and_writes_nothing(self):
        order = self._delivered_order()
        key = new_key()
        self._call(order, key, HASH_A)
        with self.assertRaises(ValidationError) as ctx, self.cr.savepoint():
            self._call(order, key, HASH_B, qty=1.0)
        self.assertIn("idempotency_key_reuse", str(ctx.exception))
        self.assertEqual(len(self._returns(order)), 1)

    def test_a_rejected_return_leaves_no_ledger_row(self):
        order = self._delivered_order()
        key = new_key()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._call(order, key, HASH_A, qty=11.0)  # more than delivered
        self.assertFalse(self.env[LOG].sudo().search([("key", "=", key)]))
        self.assertEqual(len(self._returns(order)), 0)
        self._call(order, key, HASH_A, qty=4.0)  # the key is still usable
        self.assertEqual(len(self._returns(order)), 1)

    def test_the_created_return_picking_is_stamped_with_the_key(self):
        order = self._delivered_order()
        key = new_key()
        res = self._call(order, key, HASH_A)
        picking = self.env["stock.picking"].browse(res["picking_id"])
        self.assertEqual(picking.x_hl_idempotency_key, key)
        row = self.env[LOG].sudo().search([("key", "=", key)])
        self.assertEqual(row.operation, "hl_create_return")
        self.assertEqual(row.res_model, "stock.picking")
        self.assertEqual(json.loads(row.res_ids), [picking.id])
        self.assertEqual(json.loads(row.result), res)

    def test_retry_after_the_return_exhausted_the_delivered_quantity_still_returns_the_original(
        self,
    ):
        """Without the ledger a retry would now fail the cumulative-return check."""
        order = self._delivered_order(10.0)
        key = new_key()
        first = self._call(order, key, HASH_A, qty=10.0)  # returns everything delivered
        again = self._call(order, key, HASH_A, qty=10.0)
        self.assertEqual(again, first)
        self.assertEqual(len(self._returns(order)), 1)
