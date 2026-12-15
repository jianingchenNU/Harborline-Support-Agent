from odoo import api, fields, models
from odoo.exceptions import ValidationError

CLAIM_TYPES = [
    ("damage", "Damage"),
    ("shortage", "Shortage"),
    ("wrong_item", "Wrong item"),
    ("quality", "Quality"),
    ("overpayment", "Overpayment"),
]
CLAIM_STATES = [
    ("draft", "Draft"),
    ("submitted", "Submitted"),
    ("approved", "Approved"),
    ("rejected", "Rejected"),
    ("resolved", "Resolved"),
]


class HarborlineClaim(models.Model):
    _name = "harborline.claim"
    _description = "Customer claim"
    _order = "id desc"

    name = fields.Char(string="Claim number", readonly=True, copy=False, default="/")
    order_id = fields.Many2one("sale.order", required=True, ondelete="restrict", index=True)
    partner_id = fields.Many2one(
        "res.partner",
        related="order_id.partner_id.commercial_partner_id",
        store=True,
        string="Buyer",
    )
    currency_id = fields.Many2one(related="order_id.currency_id", store=True)
    claim_type = fields.Selection(CLAIM_TYPES, required=True)
    state = fields.Selection(CLAIM_STATES, default="draft", required=True)
    reported_at = fields.Datetime(required=True, default=fields.Datetime.now)
    description = fields.Text()
    line_ids = fields.One2many("harborline.claim.line", "claim_id", string="Lines")
    amount_requested = fields.Monetary(
        compute="_compute_amount_requested", store=True, currency_field="currency_id"
    )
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
            if vals.get("name", "/") == "/":
                vals["name"] = self.env["ir.sequence"].next_by_code("harborline.claim") or "/"
        return super().create(vals_list)

    @api.depends("line_ids.amount")
    def _compute_amount_requested(self):
        for claim in self:
            claim.amount_requested = sum(claim.line_ids.mapped("amount"))


class HarborlineClaimLine(models.Model):
    _name = "harborline.claim.line"
    _description = "Customer claim line"

    claim_id = fields.Many2one("harborline.claim", required=True, ondelete="cascade", index=True)
    order_line_id = fields.Many2one("sale.order.line", required=True, ondelete="restrict")
    product_id = fields.Many2one(related="order_line_id.product_id", store=True)
    quantity = fields.Float(required=True)
    currency_id = fields.Many2one(related="claim_id.currency_id", store=True)
    amount = fields.Monetary(currency_field="currency_id")

    @api.constrains("order_line_id", "claim_id")
    def _check_order_line_belongs_to_claim_order(self):
        for line in self:
            if line.order_line_id.order_id != line.claim_id.order_id:
                raise ValidationError("A claim line must reference a line of the claim's order.")

    @api.constrains("quantity")
    def _check_quantity_positive(self):
        for line in self:
            if line.quantity <= 0:
                raise ValidationError("Claim line quantity must be positive.")
