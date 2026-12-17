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
from odoo.tools import SQL, float_compare
from odoo.tools.sql import escape_psql

from .version_token import version_scope

SALESMAN_GROUP = "sales_team.group_sale_salesman"
LEDGER = "harborline.idempotency.log"
# Every claim but a rejected one holds its units against the ordered quantity (M2 gate G2;
# round 2 R1: a resolved, paid-out claim keeps them, so the same units cannot be paid twice).
RELEASED_CLAIM_STATES = ("rejected",)
# Not translated: the gateway and the tests match on these.
CLAIM_QTY_MESSAGE = "claim quantity exceeds the ordered quantity"
CLAIM_PAYOUT_MESSAGE = "claim payout exceeds claim value"
CLAIM_REJECTED_MESSAGE = "claim is rejected"


def _lock_row(env, table, record_id):
    """Row lock for the rest of the transaction: concurrent checks of the same claim/order wait
    (and, at REPEATABLE READ, are retried by Odoo in a fresh transaction after the commit)."""
    env.cr.execute(
        SQL("SELECT id FROM %s WHERE id = %s FOR UPDATE", SQL.identifier(table), record_id)
    )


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
            wanted = {}
            for line in lines or []:
                order_line = self._hl_order_line(line.get("order_line_id"))
                quantity = float(line.get("quantity") or 0)
                if not order_line:
                    raise ValidationError(_("A claim line must reference a line of the order."))
                if quantity <= 0:
                    raise ValidationError(_("Claim line quantity must be positive."))
                wanted[order_line] = wanted.get(order_line, 0.0) + quantity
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
            self._hl_check_claim_quantities(wanted)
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

    def _hl_check_claim_quantities(self, wanted):
        """Per order line: quantity on every claim that is not rejected (draft, submitted,
        approved, resolved) + this claim <= the ordered quantity (G2, round 2 R1)."""
        _lock_row(self.env, "sale_order", self.id)
        claimed = {}
        open_lines = (
            self.env["harborline.claim.line"]
            .sudo()
            .search(
                [
                    ("claim_id.order_id", "=", self.id),
                    ("claim_id.state", "not in", RELEASED_CLAIM_STATES),
                ]
            )
        )
        for cl in open_lines:
            claimed[cl.order_line_id.id] = claimed.get(cl.order_line_id.id, 0.0) + cl.quantity
        for order_line, qty in wanted.items():
            total = claimed.get(order_line.id, 0.0) + qty
            if float_compare(total, order_line.product_uom_qty, precision_digits=6) > 0:
                raise ValidationError(CLAIM_QTY_MESSAGE)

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
            # The address is never a pattern: wildcards are escaped for `=ilike`, and the stored
            # address of each candidate is compared as well.
            contact = (
                self.env["res.partner"]
                .sudo()
                .search(
                    [
                        ("email", "=ilike", escape_psql(email)),
                        ("commercial_partner_id", "=", buyer.id),
                        ("is_company", "=", False),
                        ("x_support_verified", "=", True),
                    ],
                    order="id",
                )
                .filtered(lambda p: (p.email or "").strip().lower() == email)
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
        self,
        *,
        buyer_id,
        idempotency_key,
        payload_hash,
        expected_version,
        reason_code=None,
        fee=0.0,
    ):
        """Cancel the order; a `fee` > 0 is booked in the same transaction as ONE posted customer
        invoice linked to the order (`invoice_origin`, `x_hl_fee_for_order_id`). A paid deposit
        is never refunded, credited or netted here (M2 gate G7)."""
        self._hl_guard(buyer_id)
        fee = float(fee or 0.0)

        def run():
            _check_version(self, expected_version)
            rounding = self.currency_id.rounding
            if float_compare(fee, 0.0, precision_rounding=rounding) < 0:
                raise ValidationError(_("The cancellation fee cannot be negative."))
            if self.state == "cancel":
                raise ValidationError(_("The order is already cancelled."))
            shipped = self.sudo().picking_ids.filtered(
                lambda p: p.picking_type_code == "outgoing" and p.state == "done"
            )
            if shipped:
                raise ValidationError(_("A shipped order cannot be cancelled."))
            with version_scope(self.env):
                self.action_cancel()
                invoice = self.env["account.move"]
                if float_compare(fee, 0.0, precision_rounding=rounding) > 0:
                    invoice = self._hl_book_fee_invoice(fee, reason_code, idempotency_key)
            return [self.id], {
                "order_version": _version(self),
                "fee_invoice_id": invoice.id or None,
                "fee_invoice_number": invoice.name or None,
            }

        return self._hl_ledger("hl_cancel_order", "sale.order", idempotency_key, payload_hash, run)

    def _hl_book_fee_invoice(self, fee, reason_code, key):
        label = _("Cancellation fee for %s", self.name)
        if reason_code:
            label = f"{label} ({reason_code})"
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner_id.id,
                "currency_id": self.currency_id.id,
                "invoice_origin": self.name,
                "x_hl_fee_for_order_id": self.id,
                "ref": label,
                "x_hl_idempotency_key": key,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {"name": label, "quantity": 1, "price_unit": fee, "tax_ids": [(6, 0, [])]},
                    )
                ],
            }
        )
        invoice.action_post()
        return invoice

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
        claim_id=None,
    ):
        self._hl_guard(buyer_id)

        def run():
            move = self._hl_book(
                expected_version,
                amount,
                reason,
                source_invoice_id,
                "credit_note",
                idempotency_key,
                claim_id=claim_id,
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
        claim_id=None,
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
                claim_id=claim_id,
            )
            payments = move.matched_payment_ids | move._get_reconciled_payments()
            payments.sudo().write({"x_hl_idempotency_key": idempotency_key})
            return [move.id], {
                "move_id": move.id,
                "payment_ids": payments.ids,
                "order_version": _version(self),
            }

        return self._hl_ledger("hl_book_refund", "account.move", idempotency_key, payload_hash, run)

    def _hl_book(
        self,
        expected_version,
        amount,
        reason,
        source_invoice_id,
        kind,
        key,
        pay=False,
        claim_id=None,
    ):
        """Post a credit note against one of this order's invoices (linked by
        `x_hl_source_invoice_id`, not `reversed_entry_id`: erp-integration §10.7), optionally pay
        it out, and bump the order version once. With `claim_id` (a claim of this order) the
        move records it in `x_hl_claim_id`, and the claim's payouts may not exceed its value."""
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
        claim = self._hl_check_claim_payout(claim_id, amount)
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
                    "x_hl_claim_id": claim.id or False,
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

    def _hl_check_claim_payout(self, claim_id, amount):
        """The claim (if any) must belong to this order; Σ posted credit notes / refunds booked
        on it + `amount` <= its value (Σ claim line qty x the order line's unit price), checked
        under a row lock on the claim (G1). A rejected claim pays nothing (round 2 R1).
        Returns the claim (empty without `claim_id`)."""
        claim = self.env["harborline.claim"]
        if not claim_id:
            return claim
        claim = claim.sudo().browse(int(claim_id)).exists()
        if not claim or claim.order_id != self:
            raise ValidationError(_("The claim does not belong to the order."))
        _lock_row(self.env, "harborline_claim", claim.id)
        if claim.state in RELEASED_CLAIM_STATES:
            raise ValidationError(CLAIM_REJECTED_MESSAGE)
        value = sum(ln.quantity * ln.order_line_id.price_unit for ln in claim.line_ids)
        booked = (
            self.env["account.move"]
            .sudo()
            .search(
                [
                    ("move_type", "=", "out_refund"),
                    ("state", "=", "posted"),
                    ("x_hl_claim_id", "=", claim.id),
                ]
            )
        )
        credited = sum(booked.mapped("amount_total"))
        rounding = self.currency_id.rounding
        if float_compare(credited + amount, value, precision_rounding=rounding) > 0:
            raise ValidationError(CLAIM_PAYOUT_MESSAGE)
        return claim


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
    # The claim a credit note / refund pays out (M2 gate G1): the claim payout cap sums these.
    x_hl_claim_id = fields.Many2one(
        "harborline.claim", string="Claim", copy=False, readonly=True, index=True
    )
    # The cancelled order a cancellation-fee invoice belongs to (M2 gate G7).
    x_hl_fee_for_order_id = fields.Many2one(
        "sale.order", string="Cancellation fee for", copy=False, readonly=True, index=True
    )
