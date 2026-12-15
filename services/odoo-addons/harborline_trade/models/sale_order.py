from odoo import api, fields, models

from .version_token import version_scope


class SaleOrder(models.Model):
    _name = "sale.order"
    _inherit = ["sale.order", "harborline.versioned.mixin"]

    x_seed_ref = fields.Char(string="Seed reference", copy=False, index="btree_not_null")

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


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    x_seed_ref = fields.Char(string="Seed reference", copy=False, index="btree_not_null")

    _x_seed_ref_uniq = models.UniqueIndex(
        "(x_seed_ref) WHERE x_seed_ref IS NOT NULL", "Seed reference must be unique."
    )

    @api.model_create_multi
    def create(self, vals_list):
        with version_scope(self.env):
            lines = super().create(vals_list)
            lines.order_id._hl_mark_changed()
        return lines

    def write(self, vals):
        with version_scope(self.env):
            orders = self.order_id
            result = super().write(vals)
            (orders | self.order_id)._hl_mark_changed()
        return result

    def unlink(self):
        with version_scope(self.env):
            orders = self.order_id
            result = super().unlink()
            orders.exists()._hl_mark_changed()
        return result
