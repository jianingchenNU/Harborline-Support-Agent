from odoo import api, fields, models

from .version_token import version_scope


class AccountMove(models.Model):
    _name = "account.move"
    _inherit = ["account.move", "harborline.versioned.mixin"]

    x_seed_ref = fields.Char(string="Seed reference", copy=False, index="btree_not_null")
    x_hl_idempotency_key = fields.Char(
        string="Idempotency key", copy=False, readonly=True, index="btree_not_null"
    )

    _x_seed_ref_uniq = models.UniqueIndex(
        "(x_seed_ref) WHERE x_seed_ref IS NOT NULL", "Seed reference must be unique."
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._hl_check_vals(vals)
        with version_scope(self.env):
            records = super().create(vals_list)
            records._hl_mark_created()
        return records

    def write(self, vals):
        self._hl_check_vals(vals)
        with version_scope(self.env):
            result = super().write(vals)
            self._hl_mark_changed()
        return result

    def copy(self, default=None):
        with version_scope(self.env):
            return super().copy(default)


class AccountPayment(models.Model):
    _inherit = "account.payment"

    x_seed_ref = fields.Char(string="Seed reference", copy=False, index="btree_not_null")
    x_hl_idempotency_key = fields.Char(
        string="Idempotency key", copy=False, readonly=True, index="btree_not_null"
    )

    _x_seed_ref_uniq = models.UniqueIndex(
        "(x_seed_ref) WHERE x_seed_ref IS NOT NULL", "Seed reference must be unique."
    )
