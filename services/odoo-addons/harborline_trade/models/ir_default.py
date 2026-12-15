from odoo import _, api, models
from odoo.exceptions import AccessError


class IrDefault(models.Model):
    """Stored defaults must not grant the L/C capability: a partner manager has create/write
    access on ir.default and write access on res.partner, so without this guard they could add a
    default row for res.partner.x_lc_capable (M2.0d). ``set`` goes through create/write."""

    _inherit = "ir.default"

    def _hl_lc_field_id(self):
        return self.env["ir.model.fields"].sudo()._get("res.partner", "x_lc_capable").id

    def _hl_guard_lc_default(self, field_ids):
        if self.env.su or self.env.user.has_group("base.group_system"):
            return
        if self._hl_lc_field_id() in field_ids:
            raise AccessError(_("Only administrators can change L/C capability."))

    @api.model_create_multi
    def create(self, vals_list):
        self._hl_guard_lc_default({vals.get("field_id") for vals in vals_list})
        return super().create(vals_list)

    def write(self, vals):
        field_ids = set(self.sudo().mapped("field_id").ids)
        if "field_id" in vals:
            field_ids.add(vals["field_id"])
        self._hl_guard_lc_default(field_ids)
        return super().write(vals)
