"""Narrow server-side write helpers for the integration user (erp-integration.md §2, §10.7, §11).

Every gateway write is ONE JSON-2 call to one of these helpers. Each checks the caller (sales
user) and the acting buyer (`buyer_id` = company partner id; AccessError otherwise), then runs
its business logic through the idempotency ledger (`harborline.idempotency.log._hl_run`): the
write and its ledger row commit or roll back together, and a repeated `idempotency_key` with
the same `payload_hash` returns the stored result without writing again. Helpers that take
`expected_version` compare it inside the ledger run, i.e. after the duplicate check, so a retry
of an applied write never fails on the version. Records created here are stamped with
`x_hl_idempotency_key` (traceability; the ledger is the source of truth).
"""

from odoo import _, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import float_compare

from .version_token import version_scope

SALESMAN_GROUP = "sales_team.group_sale_salesman"
LEDGER = "harborline.idempotency.log"


def _require_salesman(env):
    if not env.user.has_group(SALESMAN_GROUP):
        raise AccessError(_("Only sales users may call this helper."))


def _require_buyer(buyer_id, owner_partner):
    """The record must belong to the acting buyer (a company partner id); the helpers write
    with sudo, so this check is what keeps one buyer away from another buyer's records."""
    if not buyer_id or owner_partner.commercial_partner_id.id != buyer_id:
        raise AccessError(_("The record does not belong to the acting buyer."))


def _check_version(order, expected_version):
    """Raise when the order moved on. The message format is parsed by the gateway (Conflict)."""
    order.invalidate_recordset(["x_hl_version"])
    current = str(order.x_hl_version or 1)
    if str(expected_version) != current:
        raise ValidationError(
            f"hl_version_conflict: order {order.name} changed current_version={current}"
        )


def _version(order):
    order.invalidate_recordset(["x_hl_version"])
    return order.x_hl_version or 1


class ResPartnerGatewayHelpers(models.Model):
    _inherit = "res.partner"

    def hl_update_contact(
        self, *, buyer_id, idempotency_key, payload_hash, name=None, phone=None, function=None
    ):
        self.ensure_one()
        _require_salesman(self.env)
        _require_buyer(buyer_id, self)

        def run():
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
            return [self.id], {
                "contact_id": self.id,
                "name": self.name,
                "phone": self.phone or False,
                "function": self.function or False,
            }

        return self.env[LEDGER]._hl_run(
            key=idempotency_key,
            payload_hash=payload_hash,
            operation="hl_update_contact",
            res_model="res.partner",
            fn=run,
        )


class SaleOrderGatewayHelpers(models.Model):
    _inherit = "sale.order"

    def _hl_guard(self, buyer_id):
        self.ensure_one()
        _require_salesman(self.env)
        _require_buyer(buyer_id, self.partner_id)

    def _hl_order_line(self, line_id):
        """The line of this order with `line_id`, or an empty recordset."""
        return self.order_line.filtered(lambda ol: ol.id == line_id)

    def _hl_ledger(self, method, res_model, idempotency_key, payload_hash, fn):
        return self.env[LEDGER]._hl_run(
            key=idempotency_key,
            payload_hash=payload_hash,
            operation=method,
            res_model=res_model,
            fn=fn,
        )

    # --- RMA ----------------------------------------------------------------------------------
    def hl_create_return(
        self, lines, reason=None, *, buyer_id, idempotency_key, payload_hash, expected_version=None
    ):
        self._hl_guard(buyer_id)

        def run():
            if expected_version is not None:
                _check_version(self, expected_version)
            with version_scope(self.env):
                res = self._hl_create_return(lines, reason)
            picking = self.env["stock.picking"].browse(res["picking_id"])
            picking.sudo().x_hl_idempotency_key = idempotency_key
            return [picking.id], res

        return self._hl_ledger(
            "hl_create_return", "stock.picking", idempotency_key, payload_hash, run
        )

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

    # --- claims and documents (no order version change) ---------------------------------------
    def hl_create_claim(
        self, *, buyer_id, idempotency_key, payload_hash, claim_type, lines, description=None
    ):
        self._hl_guard(buyer_id)

        def run():
            commands = []
            for line in lines or []:
                order_line = self._hl_order_line(line.get("order_line_id"))
                quantity = float(line.get("quantity") or 0)
                if not order_line:
                    raise ValidationError(_("A claim line must reference a line of the order."))
                if quantity <= 0:
                    raise ValidationError(_("Claim line quantity must be positive."))
                commands.append(
                    (
                        0,
                        0,
                        {
                            "order_line_id": order_line.id,
                            "quantity": quantity,
                            "amount": float(line.get("amount") or 0.0),
                        },
                    )
                )
            if not commands:
                raise ValidationError(_("A claim needs at least one line."))
            claim = self.env["harborline.claim"].create(
                {
                    "order_id": self.id,
                    "claim_type": claim_type,
                    "description": description,
                    "state": "submitted",
                    "line_ids": commands,
                    "x_hl_idempotency_key": idempotency_key,
                }
            )
            return [claim.id], {"claim_id": claim.id, "name": claim.name}

        return self._hl_ledger(
            "hl_create_claim", "harborline.claim", idempotency_key, payload_hash, run
        )

    def hl_register_document_sent(
        self, *, buyer_id, idempotency_key, payload_hash, doc_id, to_email, sent_at
    ):
        self._hl_guard(buyer_id)

        def run():
            doc = self.env["harborline.trade.document"].search(
                [("id", "=", int(doc_id)), ("order_id", "=", self.id)], limit=1
            )
            if not doc:
                raise ValidationError(_("The document does not belong to the order."))
            email = (to_email or "").strip().lower()
            buyer = self.partner_id.commercial_partner_id
            contact = (
                self.env["res.partner"]
                .sudo()
                .search(
                    [
                        ("email", "=ilike", email),
                        ("commercial_partner_id", "=", buyer.id),
                        ("is_company", "=", False),
                        ("x_support_verified", "=", True),
                    ],
                    limit=1,
                )
            )
            if not email or not contact:
                raise ValidationError(_("Documents go only to verified contacts of the buyer."))
            doc.write({"sent_at": sent_at, "sent_to": email})
            return [doc.id], {
                "doc_id": doc.id,
                "sent_at": fields.Datetime.to_string(doc.sent_at),
                "sent_to": doc.sent_to,
            }

        return self._hl_ledger(
            "hl_register_document_sent",
            "harborline.trade.document",
            idempotency_key,
            payload_hash,
            run,
        )

    # --- order changes ------------------------------------------------------------------------
    def hl_change_order_lines(
        self, *, buyer_id, idempotency_key, payload_hash, expected_version, changes
    ):
        self._hl_guard(buyer_id)

        def run():
            _check_version(self, expected_version)
            if self.state != "sale":
                raise ValidationError(_("Only confirmed orders can be changed."))
            commands = []
            for change in changes or []:
                line = self._hl_order_line(change.get("line_id"))
                if not line:
                    raise ValidationError(_("The line does not belong to the order."))
                qty = float(change.get("qty"))
                if qty < 0:
                    raise ValidationError(_("Quantities cannot be negative."))
                # Writing only the quantity makes Odoo re-price the line from the pricelist; pin
                # the agreed unit price (`technical_price_unit` feeds the recompute).
                price = float(change.get("price_unit"))
                commands.append(
                    (
                        1,
                        line.id,
                        {
                            "product_uom_qty": qty,
                            "price_unit": price,
                            "technical_price_unit": price,
                        },
                    )
                )
            if not commands:
                raise ValidationError(_("No changes given."))
            with version_scope(self.env):
                self.write({"order_line": commands})
            return [self.id], {"order_version": _version(self)}

        return self._hl_ledger(
            "hl_change_order_lines", "sale.order", idempotency_key, payload_hash, run
        )

    def hl_cancel_order(
        self, *, buyer_id, idempotency_key, payload_hash, expected_version, reason_code=None
    ):
        self._hl_guard(buyer_id)

        def run():
            _check_version(self, expected_version)
            if self.state == "cancel":
                raise ValidationError(_("The order is already cancelled."))
            shipped = self.sudo().picking_ids.filtered(
                lambda p: p.picking_type_code == "outgoing" and p.state == "done"
            )
            if shipped:
                raise ValidationError(_("A shipped order cannot be cancelled."))
            with version_scope(self.env):
                self.action_cancel()
            return [self.id], {"order_version": _version(self)}

        return self._hl_ledger("hl_cancel_order", "sale.order", idempotency_key, payload_hash, run)

    # --- credit notes and refunds -------------------------------------------------------------
    def hl_book_credit_note(
        self,
        *,
        buyer_id,
        idempotency_key,
        payload_hash,
        expected_version,
        amount,
        reason,
        source_invoice_id,
    ):
        self._hl_guard(buyer_id)

        def run():
            move = self._hl_book(
                expected_version, amount, reason, source_invoice_id, "credit_note", idempotency_key
            )
            return [move.id], {"move_id": move.id, "order_version": _version(self)}

        return self._hl_ledger(
            "hl_book_credit_note", "account.move", idempotency_key, payload_hash, run
        )

    def hl_book_refund(
        self,
        *,
        buyer_id,
        idempotency_key,
        payload_hash,
        expected_version,
        amount,
        reason,
        source_invoice_id,
    ):
        self._hl_guard(buyer_id)

        def run():
            move = self._hl_book(
                expected_version,
                amount,
                reason,
                source_invoice_id,
                "refund",
                idempotency_key,
                pay=True,
            )
            payments = move.matched_payment_ids | move._get_reconciled_payments()
            payments.sudo().write({"x_hl_idempotency_key": idempotency_key})
            return [move.id], {
                "move_id": move.id,
                "payment_ids": payments.ids,
                "order_version": _version(self),
            }

        return self._hl_ledger("hl_book_refund", "account.move", idempotency_key, payload_hash, run)

    def _hl_book(self, expected_version, amount, reason, source_invoice_id, kind, key, pay=False):
        """Post a credit note against one of this order's invoices (linked by
        `x_hl_source_invoice_id`, not `reversed_entry_id`: erp-integration §10.7), optionally pay
        it out, and bump the order version once."""
        _check_version(self, expected_version)
        currency = self.currency_id
        buyer = self.partner_id.commercial_partner_id
        invoices = self.env["account.move"].search(
            [
                ("move_type", "=", "out_invoice"),
                ("state", "=", "posted"),
                ("invoice_origin", "=", self.name),
                ("commercial_partner_id", "=", buyer.id),
            ]
        )
        source = invoices.filtered(lambda m: m.id == source_invoice_id)
        if not source:
            raise ValidationError(_("The source invoice does not belong to the order."))
        amount = float(amount)
        if float_compare(amount, 0.0, precision_rounding=currency.rounding) <= 0:
            raise ValidationError(_("The amount must be positive."))
        credited = self.env["account.move"].search(
            [
                ("move_type", "=", "out_refund"),
                ("state", "=", "posted"),
                ("x_hl_source_invoice_id", "in", invoices.ids),
            ]
        )
        paid = sum(m.amount_total - m.amount_residual for m in invoices)
        already = sum(credited.mapped("amount_total"))
        if float_compare(already + amount, paid, precision_rounding=currency.rounding) > 0:
            raise ValidationError(_("Refunded and credited total would exceed the paid amount."))
        with version_scope(self.env):
            move = self.env["account.move"].create(
                {
                    "move_type": "out_refund",
                    "partner_id": self.partner_id.id,
                    "currency_id": currency.id,
                    "x_hl_source_invoice_id": source.id,
                    "invoice_origin": self.name,
                    "ref": reason,
                    "x_hl_refund_kind": kind,
                    "x_hl_idempotency_key": key,
                    "invoice_line_ids": [
                        (
                            0,
                            0,
                            {
                                "name": reason,
                                "quantity": 1,
                                "price_unit": amount,
                                "tax_ids": [(6, 0, [])],
                            },
                        )
                    ],
                }
            )
            move.action_post()
            if pay:
                self.env["account.payment.register"].with_context(
                    active_model="account.move",
                    active_ids=move.ids,
                    dont_redirect_to_payments=True,
                ).create({}).action_create_payments()
            self._hl_mark_changed()
        return move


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
