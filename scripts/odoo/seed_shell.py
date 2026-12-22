# Runs inside `odoo shell` (variable `env` is provided). Bulk-seeds the historical business data
# from the seed JSONL directory in $HL_SEED_DIR (contracts/erp-integration.md §8, §10).
# Idempotent by `x_seed_ref`; chronological posting per journal; no lock dates.
# Prints one line `HL_SEED_RESULT=<json>` with the number of records created per kind.
import json
import os
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

SEED_DIR = Path(os.environ["HL_SEED_DIR"])
DOC_DIR = Path(os.environ.get("HL_DOC_DIR", "")) if os.environ.get("HL_DOC_DIR") else None
BATCH = 200
EXP = {"USD": 2, "EUR": 2, "GBP": 2, "AUD": 2, "JPY": 0, "BHD": 3}
SHIPPED = {"SHIPPED", "ARRIVED", "DELIVERED"}
READY_OR_LATER = SHIPPED | {"READY_TO_SHIP"}
TERMS = {
    "30/70 T/T": [(30, 0), (70, 60)],
    "100% T/T before shipment": [(100, 0)],
    "L/C at sight": [(100, 0)],
}
RATE_DATE = "2020-01-01"

E = env(
    context=dict(
        env.context,
        tracking_disable=True,
        mail_create_nolog=True,
        mail_notrack=True,
        mail_create_nosubscribe=True,
        mail_auto_subscribe_no_notify=True,
        hl_skip_version=True,  # superuser-only: no version bumps/flushes while seeding history
    )
)
created: dict[str, int] = defaultdict(int)
T0 = time.monotonic()


def log(msg):
    print(f"[seed {time.monotonic() - T0:7.1f}s] {msg}", flush=True)


def rows(name):
    path = SEED_DIR / f"{name}.jsonl"
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def money(minor, currency):
    return round(minor / 10 ** EXP[currency], EXP[currency])


def odoo_dt(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(UTC).replace(tzinfo=None)


def existing(model, refs):
    found = {}
    refs = list(refs)
    for i in range(0, len(refs), 5000):
        for rec in E[model].search([("x_seed_ref", "in", refs[i : i + 5000])]):
            found[rec.x_seed_ref] = rec
    return found


def chunks(seq, n=BATCH):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


def commit(what):
    env.cr.commit()
    log(what)


# --- 1. currencies, rates, pricelists, payment terms, incoterms ---------------------------------
company = E.company
fx = {r["currency"]: r["units_per_usd"] for r in rows("fx_rates")}
currencies = {}
for code in sorted(set(fx) | {"USD"}):
    cur = E["res.currency"].with_context(active_test=False).search([("name", "=", code)], limit=1)
    if not cur.active:
        cur.active = True
    currencies[code] = cur
    if code != company.currency_id.name and code in fx:
        rate = E["res.currency.rate"].search(
            [
                ("currency_id", "=", cur.id),
                ("name", "=", RATE_DATE),
                ("company_id", "=", company.id),
            ]
        )
        if not rate:
            E["res.currency.rate"].create(
                {
                    "currency_id": cur.id,
                    "name": RATE_DATE,
                    "rate": float(fx[code]),
                    "company_id": company.id,
                }
            )
pricelists = {}
for code, cur in currencies.items():
    pl = E["product.pricelist"].search([("name", "=", f"HL {code}")], limit=1)
    if not pl:
        pl = E["product.pricelist"].create({"name": f"HL {code}", "currency_id": cur.id})
    pricelists[code] = pl
terms = {}
for name, lines in TERMS.items():
    term = E["account.payment.term"].search([("name", "=", name)], limit=1)
    if not term:
        term = E["account.payment.term"].create(
            {
                "name": name,
                "line_ids": [
                    (
                        0,
                        0,
                        {
                            "value": "percent",
                            "value_amount": pct,
                            "nb_days": days,
                            "delay_type": "days_after",
                        },
                    )
                    for pct, days in lines
                ],
            }
        )
    terms[name] = term
incoterms = {i.code: i for i in E["account.incoterms"].search([])}
countries = {c.code: c for c in E["res.country"].search([])}
commit("reference data ready")

# --- 2. products ---------------------------------------------------------------------------------
product_rows = rows("products")
have = existing("product.template", [r["ref"] for r in product_rows])
new = [r for r in product_rows if r["ref"] not in have]
for batch in chunks(new, 500):
    E["product.template"].create(
        [
            {
                "name": r["name"],
                "default_code": r["sku"],
                "list_price": money(r["list_price_usd_minor"], "USD"),
                "type": "consu",
                "is_storable": True,
                "invoice_policy": "order",
                "taxes_id": [(6, 0, [])],
                "supplier_taxes_id": [(6, 0, [])],
                "x_hs_code": r["hs_code"] or False,
                "x_moq": r["moq"],
                "x_carton_qty": r["carton_qty"],
                "x_certifications": ",".join(r["certifications"]) or False,
                "x_seed_ref": r["ref"],
            }
            for r in batch
        ]
    )
    created["products"] += len(batch)
templates = existing("product.template", [r["ref"] for r in product_rows])
products = {ref: tmpl.product_variant_id for ref, tmpl in templates.items()}
commit(f"products: {created['products']} new")

# --- 3. buyers and contacts ---------------------------------------------------------------------------
buyer_rows = rows("buyers")
have = existing("res.partner", [r["ref"] for r in buyer_rows])
new = [r for r in buyer_rows if r["ref"] not in have]
for batch in chunks(new, 500):
    E["res.partner"].create(
        [
            {
                "name": r["name"],
                "ref": r["ref"],
                "is_company": True,
                "country_id": countries[r["country"]].id if r["country"] in countries else False,
                "x_hl_currency_id": currencies[r["currency"]].id,
                "x_hl_incoterm_id": incoterms[r["incoterm"]].id
                if r["incoterm"] in incoterms
                else False,
                "property_payment_term_id": terms[r["payment_terms"]].id,
                "property_product_pricelist": pricelists[r["currency"]].id,
                "x_account_flags": ",".join(r["flags"]) or False,
                "x_lc_capable": bool(r.get("lc_capable", False)),
                "x_seed_ref": r["ref"],
            }
            for r in batch
        ]
    )
    created["buyers"] += len(batch)
buyers = existing("res.partner", [r["ref"] for r in buyer_rows])
contact_rows = rows("contacts")
have = existing("res.partner", [r["ref"] for r in contact_rows])
new = [r for r in contact_rows if r["ref"] not in have and r["buyer_ref"] in buyers]
for batch in chunks(new, 500):
    E["res.partner"].create(
        [
            {
                "name": r["name"],
                "email": r["email"],
                "ref": r["ref"],
                "type": "contact",
                "parent_id": buyers[r["buyer_ref"]].id,
                "x_support_verified": r["verified"],
                "x_seed_ref": r["ref"],
            }
            for r in batch
        ]
    )
    created["contacts"] += len(batch)
commit(f"buyers: {created['buyers']} new, contacts: {created['contacts']} new")

# --- 4. orders: create → confirm → historical date → cancel / stock -----------------------------------
order_rows = sorted(rows("orders"), key=lambda r: (r["date_order"], r["so_no"]))
lines_by_order = defaultdict(list)
for ln in rows("order_lines"):
    lines_by_order[ln["order_ref"]].append(ln)
shipments = {s["order_ref"]: s for s in rows("shipments")}
events_by_shipment = defaultdict(list)
for ev in rows("events"):
    events_by_shipment[ev["shipment_ref"]].append(ev)

have_orders = existing("sale.order", [r["ref"] for r in order_rows])
new_orders = [r for r in order_rows if r["ref"] not in have_orders and r["buyer_ref"] in buyers]
# M6.2a: an order that carries `ship_to_country` / `consignee` gets its own ship-to partner: a
# child of the buyer, name = the consignee, country from `ship_to_country`, type delivery and
# is_company True, so its `commercial_company_name` is the consignee (a child that is not a company
# would give the buyer's name) and `address_get(["delivery"])` of the buyer never picks it (the
# search stops at company children): every other order keeps the default ship-to, the buyer
# itself. Idempotent by `x_seed_ref` "<order ref>:ship-to"; no `ref`, so no buyer lookup sees it.
ship_to_rows = [r for r in new_orders if r.get("ship_to_country") or r.get("consignee")]
ship_to_refs = [f"{r['ref']}:ship-to" for r in ship_to_rows]
have = existing("res.partner", ship_to_refs)
new = [r for r in ship_to_rows if f"{r['ref']}:ship-to" not in have]
for batch in chunks(new, 500):
    E["res.partner"].create(
        [
            {
                "name": r.get("consignee") or buyers[r["buyer_ref"]].name,
                "parent_id": buyers[r["buyer_ref"]].id,
                "type": "delivery",
                "is_company": True,
                "country_id": countries[r["ship_to_country"]].id
                if r.get("ship_to_country") in countries
                else False,
                "x_seed_ref": f"{r['ref']}:ship-to",
            }
            for r in batch
        ]
    )
    created["ship_to_partners"] += len(batch)
ship_to = existing("res.partner", ship_to_refs)
out_types = E["stock.picking.type"].search([("code", "=", "outgoing")])
reservation = {t.id: t.reservation_method for t in out_types}
out_types.write({"reservation_method": "manual"})  # restored after the order phase
for batch in chunks(new_orders):
    vals = []
    for r in batch:
        cur = r["currency"]
        vals.append(
            {
                "name": r["so_no"],
                "partner_id": buyers[r["buyer_ref"]].id,
                "client_order_ref": r["po_no"] or False,
                "pricelist_id": pricelists[cur].id,
                "payment_term_id": terms[r["payment_terms"]].id,
                "incoterm": incoterms[r["incoterm"]].id if r["incoterm"] in incoterms else False,
                "x_seed_ref": r["ref"],
                # M6.2a: only an order with a ship-to; every other order as before
                **(
                    {"partner_shipping_id": ship_to[f"{r['ref']}:ship-to"].id}
                    if f"{r['ref']}:ship-to" in ship_to
                    else {}
                ),
                "order_line": [
                    (
                        0,
                        0,
                        {
                            "product_id": products[ln["product_ref"]].id,
                            "product_uom_qty": ln["qty"],
                            "price_unit": money(ln["price_unit_minor"], cur),
                            "technical_price_unit": money(ln["price_unit_minor"], cur),
                            "tax_ids": [(6, 0, [])],
                            "x_seed_ref": ln["ref"],
                        },
                    )
                    for ln in lines_by_order[r["ref"]]
                    if ln["product_ref"] in products
                ],
            }
        )
    orders = E["sale.order"].create(vals)
    orders.action_confirm()
    by_ref = {o.x_seed_ref: o for o in orders}
    for r in batch:
        by_ref[r["ref"]].date_order = odoo_dt(r["date_order"])
    cancelled = orders.filtered(
        lambda o: o.x_seed_ref in {r["ref"] for r in batch if r["status"] == "CANCELLED"}
    )
    if cancelled:
        cancelled.action_cancel()
    # Historical stock states are written directly (no quants, no valuation): reservation and
    # validation through the ORM cost ~0.8 s per order. Live flows (returns, cancels) use the ORM.
    by_status = {r["ref"]: r["status"] for r in batch}
    dates = {r["ref"]: r["date_order"] for r in batch}
    ready_ids, done_rows, bl_rows = [], [], []
    for o in orders:
        status = by_status[o.x_seed_ref]
        outgoing = o.picking_ids.filtered(
            lambda p: p.picking_type_code == "outgoing" and p.state != "cancel"
        )
        ship = shipments.get(o.x_seed_ref)
        for p in outgoing:
            if ship:
                bl_rows.append((p.id, ship["bl_number"]))
            if status == "READY_TO_SHIP":
                ready_ids.append(p.id)
            elif status in SHIPPED:
                depa = (
                    [
                        e["event_datetime"]
                        for e in events_by_shipment[ship["ref"]]
                        if e["code"] == "DEPA" and e["event_type"] == "TRANSPORT"
                    ]
                    if ship
                    else []
                )
                done_at = odoo_dt(min(depa) if depa else dates[o.x_seed_ref])
                done_rows.append((p.id, done_at))
    E.flush_all()
    cr = env.cr
    if ready_ids:
        cr.execute(
            "UPDATE stock_move SET state='assigned' WHERE picking_id = ANY(%s)", (ready_ids,)
        )
        cr.execute("UPDATE stock_picking SET state='assigned' WHERE id = ANY(%s)", (ready_ids,))
    if done_rows:
        ids = [pid for pid, _ in done_rows]
        cr.execute(
            "UPDATE stock_move SET state='done', quantity=product_uom_qty, picked=true"
            " WHERE picking_id = ANY(%s)",
            (ids,),
        )
        for pid, done_at in done_rows:
            cr.execute(
                "UPDATE stock_picking SET state='done', date_done=%s WHERE id=%s", (done_at, pid)
            )
            cr.execute("UPDATE stock_move SET date=%s WHERE picking_id=%s", (done_at, pid))
    for pid, bl in bl_rows:
        cr.execute("UPDATE stock_picking SET x_bl_number=%s WHERE id=%s", (bl, pid))
    E.invalidate_all()
    created["orders"] += len(batch)
    commit(f"orders: {created['orders']}/{len(new_orders)}")

for t in out_types:
    t.reservation_method = reservation[t.id]
env.cr.commit()
orders_by_ref = existing("sale.order", [r["ref"] for r in order_rows])

# --- 5. invoices and credit notes, posted in date order -------------------------------------------
invoice_rows = rows("invoices")
cn_rows = rows("credit_notes")
have_moves = existing("account.move", [r["ref"] for r in invoice_rows + cn_rows])
first_invoice_ref = {}
for r in sorted(invoice_rows, key=lambda r: (r["date"], r["ref"])):
    first_invoice_ref.setdefault(r["order_ref"], r["ref"])
docs = []
for r in invoice_rows:
    if r["ref"] not in have_moves and r["order_ref"] in orders_by_ref:
        docs.append(("out_invoice", r))
for r in cn_rows:
    if (
        r["ref"] not in have_moves
        and r["order_ref"] in orders_by_ref
        and r["order_ref"] in first_invoice_ref
    ):
        docs.append(("out_refund", r))
docs.sort(key=lambda d: (d[1]["date"], d[0] == "out_refund", d[1]["ref"]))
for batch in chunks(docs, 500):
    # credit notes point at their source invoice, which is earlier and therefore already posted
    src = existing(
        "account.move", [first_invoice_ref[r["order_ref"]] for k, r in batch if k == "out_refund"]
    )
    vals = []
    for kind, r in batch:
        order = orders_by_ref[r["order_ref"]]
        cur = r["currency"]
        label = (
            f"{r['kind'].title()} invoice {order.name}" if kind == "out_invoice" else r["reason"]
        )
        v = {
            "move_type": kind,
            "partner_id": order.partner_id.commercial_partner_id.id,
            "currency_id": currencies[cur].id,
            "invoice_date": r["date"][:10],
            "date": r["date"][:10],
            "invoice_origin": order.name,
            "ref": label,
            "x_seed_ref": r["ref"],
            "invoice_line_ids": [
                (
                    0,
                    0,
                    {
                        "name": label,
                        "quantity": 1,
                        "price_unit": money(r["amount_minor"], cur),
                        "tax_ids": [(6, 0, [])],
                    },
                )
            ],
        }
        if kind == "out_refund":
            source = src.get(first_invoice_ref[r["order_ref"]])
            v["x_hl_refund_kind"] = "credit_note"
            v["x_hl_source_invoice_id"] = source.id if source else False
        vals.append(v)
    moves = E["account.move"].create(vals)
    moves.action_post()
    created["invoices"] += sum(1 for k, _ in batch if k == "out_invoice")
    created["credit_notes"] += sum(1 for k, _ in batch if k == "out_refund")
    commit(f"moves: {created['invoices']} invoices, {created['credit_notes']} credit notes")

# --- 6. payments, in date order, reconciled with their invoice ------------------------------------
pay_rows = sorted(rows("payments"), key=lambda r: (r["date"], r["ref"]))
have_pay = existing("account.payment", [r["ref"] for r in pay_rows])
invoices = existing("account.move", [r["invoice_ref"] for r in pay_rows])
bank = E["account.journal"].search(
    [("type", "=", "bank"), ("company_id", "=", company.id)], limit=1
)
new = [r for r in pay_rows if r["ref"] not in have_pay and r["invoice_ref"] in invoices]
for batch in chunks(new, 500):
    payments = E["account.payment"].create(
        [
            {
                "payment_type": "inbound",
                "partner_type": "customer",
                "partner_id": invoices[r["invoice_ref"]].commercial_partner_id.id,
                "amount": money(r["amount_minor"], r["currency"]),
                "currency_id": currencies[r["currency"]].id,
                "date": r["date"][:10],
                "journal_id": bank.id,
                "memo": invoices[r["invoice_ref"]].name,
                "x_seed_ref": r["ref"],
            }
            for r in batch
        ]
    )
    payments.action_post()
    for r, pay in zip(batch, payments, strict=True):
        inv = invoices[r["invoice_ref"]]
        lines = (inv.line_ids | pay.move_id.line_ids).filtered(
            lambda ln: ln.account_id.account_type == "asset_receivable" and not ln.reconciled
        )
        if len(lines) > 1:
            lines.reconcile()
    created["payments"] += len(batch)
    commit(f"payments: {created['payments']}/{len(new)}")

# --- 7. trade documents (+ PDF attachments when HL_DOC_DIR is given) ------------------------------
doc_rows = rows("documents")
have_docs = existing("harborline.trade.document", [r["ref"] for r in doc_rows])
new = [r for r in doc_rows if r["ref"] not in have_docs and r["order_ref"] in orders_by_ref]
for batch in chunks(new, 1000):
    docs = E["harborline.trade.document"].create(
        [
            {
                "name": r["number"],
                "order_id": orders_by_ref[r["order_ref"]].id,
                "doc_type": r["doc_type"],
                "issued_at": odoo_dt(r["issued_at"]),
                "x_seed_ref": r["ref"],
            }
            for r in batch
        ]
    )
    if DOC_DIR is not None:
        attachments = []
        for r, doc in zip(batch, docs, strict=True):
            pdf = DOC_DIR / f"{r['ref']}.pdf"
            if pdf.exists():
                attachments.append(
                    {
                        "name": f"{r['number']}.pdf",
                        "raw": pdf.read_bytes(),
                        "mimetype": "application/pdf",
                        "res_model": "harborline.trade.document",
                        "res_id": doc.id,
                    }
                )
        if attachments:
            atts = E["ir.attachment"].create(attachments)
            for att in atts:
                E["harborline.trade.document"].browse(att.res_id).attachment_id = att.id
            created["attachments"] += len(atts)
    created["documents"] += len(batch)
    commit(f"documents: {created['documents']}/{len(new)}")

# --- 8. sequences for live orders/claims continue after the seeded numbers ------------------------
seq = E.ref("sale.seq_sale_order", raise_if_not_found=False)
if seq and not seq.prefix.startswith("SO-"):
    seq.write({"prefix": "SO-%(year)s-", "padding": 5, "number_next": 20001})
env.cr.commit()
TOTAL_MODELS = {
    "products": "product.template",
    "partners": "res.partner",
    "orders": "sale.order",
    "order_lines": "sale.order.line",
    "moves": "account.move",
    "payments": "account.payment",
    "documents": "harborline.trade.document",
}
totals = {k: E[m].search_count([("x_seed_ref", "!=", False)]) for k, m in TOTAL_MODELS.items()}
totals["pickings_done"] = E["stock.picking"].search_count(
    [("picking_type_code", "=", "outgoing"), ("state", "=", "done"), ("x_bl_number", "!=", False)]
)
print("HL_SEED_TOTALS=" + json.dumps(dict(sorted(totals.items())), sort_keys=True), flush=True)
print("HL_SEED_RESULT=" + json.dumps(dict(sorted(created.items())), sort_keys=True), flush=True)
