from odoo import fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    x_support_verified = fields.Boolean(
        string="Verified for support", default=False, help="Contact may receive account data."
    )
    x_account_flags = fields.Char(
        string="Account flags", help="Comma list: vip, credit_hold, sanctions_review"
    )
    x_hl_currency_id = fields.Many2one("res.currency", string="Trading currency")
    x_hl_incoterm_id = fields.Many2one("account.incoterms", string="Default incoterm")
    x_seed_ref = fields.Char(string="Seed reference", copy=False, index="btree_not_null")

    _x_seed_ref_uniq = models.UniqueIndex(
        "(x_seed_ref) WHERE x_seed_ref IS NOT NULL", "Seed reference must be unique."
    )

    def _hl_flags(self):
        self.ensure_one()
        return {f.strip().lower() for f in (self.x_account_flags or "").split(",") if f.strip()}
