from odoo import fields, models

DOC_TYPES = [
    ("PI", "Proforma invoice"),
    ("CI", "Commercial invoice"),
    ("PL", "Packing list"),
    ("BL_COPY", "Bill of lading (copy)"),
    ("COO", "Certificate of origin"),
    ("TEST_REPORT", "Test report"),
]


class HarborlineTradeDocument(models.Model):
    _name = "harborline.trade.document"
    _description = "Issued export document"
    _order = "issued_at desc, id desc"

    name = fields.Char(string="Document number", required=True)
    order_id = fields.Many2one("sale.order", required=True, ondelete="restrict", index=True)
    doc_type = fields.Selection(DOC_TYPES, required=True)
    issued_at = fields.Datetime()
    attachment_id = fields.Many2one("ir.attachment", ondelete="set null")
    sent_at = fields.Datetime()
    sent_to = fields.Char()
    x_seed_ref = fields.Char(string="Seed reference", copy=False, index="btree_not_null")

    _x_seed_ref_uniq = models.UniqueIndex(
        "(x_seed_ref) WHERE x_seed_ref IS NOT NULL", "Seed reference must be unique."
    )
    _order_type_name_uniq = models.Constraint(
        "UNIQUE(order_id, doc_type, name)", "This document is already registered for the order."
    )
