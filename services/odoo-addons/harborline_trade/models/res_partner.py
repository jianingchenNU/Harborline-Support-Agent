from odoo import _, api, fields, models
from odoo.exceptions import AccessError


class ResPartner(models.Model):
    _inherit = "res.partner"

    x_support_verified = fields.Boolean(
        string="Verified for support", default=False, help="Contact may receive account data."
    )
    x_account_flags = fields.Char(
        string="Account flags", help="Comma list: vip, credit_hold, sanctions_review"
    )
    x_lc_capable = fields.Boolean(
        string="L/C capable",
        default=False,
        copy=False,
        help="The buyer may pay by letter of credit at sight. The default payment terms stay in "
        "property_payment_term_id. Read-only for the integration user (seed/admin only).",
    )
    x_hl_currency_id = fields.Many2one("res.currency", string="Trading currency")
    x_hl_incoterm_id = fields.Many2one("account.incoterms", string="Default incoterm")
    x_seed_ref = fields.Char(string="Seed reference", copy=False, index="btree_not_null")

    _x_seed_ref_uniq = models.UniqueIndex(
        "(x_seed_ref) WHERE x_seed_ref IS NOT NULL", "Seed reference must be unique."
    )

    def _hl_may_set_lc_capable(self):
        """Only the superuser (seeding) and system admins may set the L/C capability; the
        integration user reads it but cannot grant itself payment terms."""
        return self.env.su or self.env.user.has_group("base.group_system")

    def _hl_refuse_lc_capable(self):
        raise AccessError(_("Only administrators can change L/C capability."))

    @api.model_create_multi
    def create(self, vals_list):
        may_set = self._hl_may_set_lc_capable()
        if not may_set and any(vals.get("x_lc_capable") for vals in vals_list):
            self._hl_refuse_lc_capable()
        partners = super().create(vals_list)
        # Defaults are merged inside super() (context default_x_lc_capable, ir.default rows),
        # so check the created records too; raising rolls the whole create back (M2.0d).
        if not may_set and any(partners.sudo().mapped("x_lc_capable")):
            self._hl_refuse_lc_capable()
        return partners

    def write(self, vals):
        if "x_lc_capable" in vals and not self._hl_may_set_lc_capable():
            self._hl_refuse_lc_capable()
        return super().write(vals)

    def _hl_flags(self):
        self.ensure_one()
        return {f.strip().lower() for f in (self.x_account_flags or "").split(",") if f.strip()}
