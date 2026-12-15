from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = "product.template"

    x_hs_code = fields.Char(string="HS code")
    x_moq = fields.Integer(string="MOQ")
    x_carton_qty = fields.Integer(string="Carton quantity")
    x_certifications = fields.Char(string="Certifications", help="Comma list, e.g. LFGB, FDA")
    x_seed_ref = fields.Char(string="Seed reference", copy=False, index="btree_not_null")

    _x_seed_ref_uniq = models.UniqueIndex(
        "(x_seed_ref) WHERE x_seed_ref IS NOT NULL", "Seed reference must be unique."
    )
