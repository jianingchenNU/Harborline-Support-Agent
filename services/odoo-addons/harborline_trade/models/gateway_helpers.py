"""Narrow server-side helpers for the integration user (erp-integration.md §2, §10.7).

The integration user keeps least privilege (no Partner Manager, no Inventory group). These
two operations check the caller, accept an allowlist only, and write with sudo.
"""

from odoo import _, fields, models
from odoo.exceptions import AccessError, ValidationError

from .version_token import version_scope

SALESMAN_GROUP = "sales_team.group_sale_salesman"


def _require_salesman(env):
    if not env.user.has_group(SALESMAN_GROUP):
        raise AccessError(_("Only sales users may call this helper."))


def _require_buyer(buyer_id, owner_partner):
    """The record must belong to the acting buyer (a company partner id); the helpers write
    with sudo, so this check is what keeps one buyer away from another buyer's records."""
    if not buyer_id or owner_partner.commercial_partner_id.id != buyer_id:
        raise AccessError(_("The record does not belong to the acting buyer."))


class ResPartnerGatewayHelpers(models.Model):
    _inherit = "res.partner"

    def hl_update_contact(self, *, buyer_id, name=None, phone=None, function=None):
        self.ensure_one()
        _require_salesman(self.env)
        _require_buyer(buyer_id, self)
        if self.is_company or not self.parent_id:
            raise ValidationError(_("Only contacts of a buyer company can be updated."))
        vals = {
            key: value
            for key, value in (("name", name), ("phone", phone), ("function", function))
            if value is not None
        }
        if not vals:
            raise ValidationError(_("Nothing to update."))
        self.sudo().write(vals)
        return True


class SaleOrderGatewayHelpers(models.Model):
    _inherit = "sale.order"

    def hl_create_return(self, lines, reason=None, *, buyer_id):
        self.ensure_one()
        _require_salesman(self.env)
        _require_buyer(buyer_id, self.partner_id)
        with version_scope(self.env):
            return self._hl_create_return(lines, reason)

    def _hl_check_cumulative_return(self, wanted):
        """Per SKU: earlier returns (any state but cancelled) + this request <= delivered."""
        pickings = self.sudo().picking_ids
        delivered, returned = {}, {}
        for picking in pickings.filtered(lambda p: p.state != "cancel"):
            if picking.picking_type_code == "outgoing" and picking.state == "done":
                bucket = delivered
            elif picking.picking_type_code == "incoming":
                bucket = returned
            else:
                continue
            for move in picking.move_ids.filtered(lambda m: m.state != "cancel"):
                sku = move.product_id.default_code
                bucket[sku] = bucket.get(sku, 0.0) + move.product_uom_qty
        for sku, qty in wanted.items():
            if returned.get(sku, 0.0) + qty > delivered.get(sku, 0.0):
                raise ValidationError(
                    _(
                        "Return quantity for %s exceeds delivered (%s delivered, %s returned).",
                        sku,
                        delivered.get(sku, 0.0),
                        returned.get(sku, 0.0),
                    )
                )

    def _hl_create_return(self, lines, reason):
        pickings = self.sudo().picking_ids.filtered(
            lambda p: p.picking_type_code == "outgoing" and p.state == "done"
        )
        if not pickings:
            raise ValidationError(_("The order has no delivered picking to return."))
        picking = pickings.sorted("id")[-1]
        wanted = {}
        for line in lines or []:
            sku, qty = line.get("sku"), float(line.get("qty") or 0)
            if not sku or qty <= 0:
                raise ValidationError(_("Each return line needs a sku and a positive qty."))
            wanted[sku] = wanted.get(sku, 0.0) + qty
        if not wanted:
            raise ValidationError(_("A return needs at least one line."))
        self._hl_check_cumulative_return(wanted)
        wizard = (
            self.env["stock.return.picking"]
            .sudo()
            .with_context(
                active_model="stock.picking", active_id=picking.id, active_ids=picking.ids
            )
            .create({"picking_id": picking.id})
        )
        seen = set()
        for rline in wizard.product_return_moves:
            sku = rline.product_id.default_code
            if sku in wanted:
                delivered = rline.move_id.quantity
                if wanted[sku] > delivered:
                    raise ValidationError(_("Return quantity for %s exceeds delivered.", sku))
                rline.quantity = wanted[sku]
                seen.add(sku)
            else:
                rline.quantity = 0
        missing = set(wanted) - seen
        if missing:
            raise ValidationError(_("Not delivered on this order: %s", ", ".join(sorted(missing))))
        wizard.action_create_returns()
        returned = (
            self.sudo()
            .picking_ids.filtered(
                lambda p: p.picking_type_code == "incoming" and p.id not in pickings.ids
            )
            .sorted("id")[-1:]
        )
        if reason and returned:
            returned.origin = f"{returned.origin or ''} RMA: {reason}".strip()
        self._hl_mark_changed()
        return {"picking_id": returned.id, "name": returned.name, "state": returned.state}


class AccountMoveRefundKind(models.Model):
    _inherit = "account.move"

    x_hl_refund_kind = fields.Selection(
        [("credit_note", "Credit note"), ("refund", "Cash refund")],
        string="Harborline refund kind",
        copy=False,
    )
    # Link a credit note to the invoice it credits without `reversed_entry_id`, which would
    # auto-reconcile it against the invoice on post (erp-integration §10.7).
    x_hl_source_invoice_id = fields.Many2one(
        "account.move", string="Credited invoice", copy=False, index="btree_not_null"
    )
