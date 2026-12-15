from odoo import fields, models


class StockPicking(models.Model):
    _inherit = "stock.picking"

    # carrier_tracking_ref needs the delivery module, which we do not install (§10.6).
    x_bl_number = fields.Char(string="B/L number", index="btree_not_null", copy=False)
    x_seed_ref = fields.Char(string="Seed reference", copy=False, index="btree_not_null")
    x_hl_idempotency_key = fields.Char(
        string="Idempotency key", copy=False, readonly=True, index="btree_not_null"
    )

    _x_seed_ref_uniq = models.UniqueIndex(
        "(x_seed_ref) WHERE x_seed_ref IS NOT NULL", "Seed reference must be unique."
    )
