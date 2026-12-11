# Contract — ERP & logistics integration (Odoo 19 + DCSA logistics service)

Status: v1.1 (replaces the self-designed `erp-mock` of v1.0)

## 1. Why this design
- **System of record = a real ERP.** Harborline runs **Odoo 19 Community** (LGPL-3,
  self-hosted). Sales orders, deliveries, invoices, credit notes, customers and currencies
  use Odoo's own standard models, so the data structure matches what real exporters run.
- **Logistics lives outside the ERP**, as in real export companies: container and vessel
  events come from carriers/visibility platforms. We simulate that with
  `services/logistics-mock`, which speaks the **DCSA Track & Trace 2.2** event model.
- **Odoo does not know about our safety model** (approval tokens, idempotency keys,
  policy re-checks). Those stay in `commerce-mcp`, which is the only writer to Odoo.
- **Tests do not need Odoo.** Everything goes through an `ErpGateway` port with two
  adapters; deterministic CI uses the fake one.

```mermaid
flowchart LR
  W[worker / SOP agent] -->|MCP| MCP[commerce-mcp]
  MCP --> GW[ErpGateway port]
  GW --> OA[OdooAdapter<br/>JSON-2 API]
  GW --> FA[FakeErpAdapter<br/>in-memory, CI]
  OA --> ODOO[(Odoo 19 Community<br/>+ harborline_trade addon)]
  MCP --> LG[LogisticsGateway]
  LG --> LM[logistics-mock<br/>DCSA T&T 2.2 events]
  MCP --> MDB[(mcp schema in app Postgres:<br/>idempotency, token jti, locks, audit)]
```

## 2. Odoo setup
- Image `odoo:19` (pin exact digest at M1), its own database `odoo` on the shared Postgres
  server (separate DB, separate role). Modules: `sale_management`, `stock`, `account`
  (Invoicing), `contacts`, `l10n_generic_coa` (generic chart of accounts), plus our addon
  `harborline_trade`. Company currency USD; multi-currency on (EUR, GBP, AUD, …).
- **API:** JSON-2 (`POST /json/2/<model>/<method>`, `Authorization: bearer <api key>`,
  `X-Odoo-Database` header). Do **not** use `/xmlrpc` or `/jsonrpc` (deprecated in 19).
- **Integration user** `svc_support_agent` with an API key and minimal groups
  (Sales: User own+all docs read, Inventory read, Invoicing: Billing). It cannot change
  bank accounts, users, or accounting configuration. The key lives only in commerce-mcp.
- **M1 rule:** field names below are the expected Odoo 19 names. Before coding, the agent
  runs `scripts/odoo_introspect.py` (calls `fields_get` on every model listed) and commits
  `specs/001-support-agent/contracts/odoo-fields.snapshot.json` (the `contracts/` path in
  AGENTS.md and tasks.md means this folder). If a name differs, update this table, not the code
  comments.

## 3. Custom addon `harborline_trade` (small, in `services/odoo-addons/harborline_trade`)
Only what Odoo Community lacks:

| Model / field | Purpose |
|---|---|
| `res.partner.x_support_verified` (bool) | Contact may receive account data (spec FR-ID-01) |
| `res.partner.x_account_flags` (char, comma list) | `vip`, `credit_hold`, `sanctions_review` |
| `product.template.x_hs_code`, `x_moq`, `x_carton_qty`, `x_certifications` | Export product data |
| `harborline.claim` (+ `harborline.claim.line`) | Damage/shortage/wrong-item/quality claims (Community has no helpdesk) |
| `harborline.trade.document` | Registry of issued export documents (PI, CI, PL, BL_COPY, COO, TEST_REPORT) linked to `sale.order`, file in `ir.attachment` |

The addon has its own Odoo unit tests (`odoo-bin --test-tags harborline_trade`).

## 4. Domain → Odoo mapping

| Our concept | Odoo 19 model / field | Notes |
|---|---|---|
| Buyer (company) | `res.partner` with `is_company=True` | `commercial_partner_id` used for buyer scoping |
| Buyer contact | child `res.partner` (`parent_id` = buyer), `email`, `x_support_verified` | |
| SO number | `sale.order.name` | Sequence prefix configured to `SO-2026-` |
| Buyer PO number | `sale.order.client_order_ref` | Customer reference field |
| Incoterm | `sale.order.incoterm` → `account.incoterms` | Seed EXW/FOB/CIF/DAP/DDP |
| Payment terms | `sale.order.payment_term_id` → `account.payment.term` | 30/70 T/T, 100% before shipment, L/C at sight |
| Order lines | `sale.order.line` (`product_id`, `product_uom_qty`, `price_unit`) | |
| Order status | `sale.order.state` + delivery/invoice status + logistics milestone | Derived, see §6 |
| Delivery / packing | `stock.picking` (outgoing); `carrier_tracking_ref` = B/L number | Link to logistics shipment |
| PI | quotation/order report of `sale.order` | registered as `harborline.trade.document` |
| CI | customer invoice `account.move` (`move_type='out_invoice'`) | |
| Paid / balance | invoice `amount_residual`, `payment_state`; `account.payment` | |
| Credit note | `account.move` `move_type='out_refund'` via `account.move.reversal` | |
| Cash refund | outbound `account.payment` reconciled with the credit note | |
| Cancellation | `sale.order.action_cancel` | Fee booked as a separate invoice line if policy says so |
| FX rates | `res.currency.rate` | Policy reads rates through the gateway |
| Claims | `harborline.claim` | |

## 5. `ErpGateway` port (Python Protocol in `packages/erp_gateway`)
Async methods with Pydantic return types: `find_contact_by_email`, `get_buyer`,
`list_orders`, `get_order(ref)`, `get_invoices(so_no)`, `list_documents`, `get_product`,
`search_products`, `get_claims`, `get_refund_history`, `get_fx_rate`,
`create_claim`, `register_document_sent`, `change_order_lines`, `cancel_order`,
`create_credit_note`, `create_refund`, `create_rma`, `update_contact`.

- **Version token:** every entity returned carries `version: str`, an **opaque** token:
  callers compare it for equality only (never parse or order it).
  `OdooAdapter`: `write_date` of the record (ISO string; for orders, max of order + lines).
  `FakeErpAdapter`: monotonically increasing integer as string.
- **Concurrency:** Odoo has no compare-and-set. commerce-mcp therefore (1) takes a Postgres
  advisory lock in the `mcp` schema keyed by entity (`so_no`), (2) re-reads the version,
  (3) compares with `expected_version`, (4) writes, (5) releases. All Odoo writes go through
  commerce-mcp, so this serializes writers. The remaining gap (a human editing in the Odoo
  UI between steps 2 and 4) is documented in risks.md B12 and accepted for v1.
- **Contract tests:** `tests/contract/test_erp_gateway.py` runs the same suite against both
  adapters. Fake runs in CI; Odoo runs nightly (`@odoo` marker) against a seeded container.

## 6. Order status derivation (single function, unit-tested)
`PENDING_DEPOSIT` (order confirmed, deposit invoice unpaid) → `IN_PRODUCTION`
(deposit paid, picking not ready) → `READY_TO_SHIP` (picking `assigned`) → `SHIPPED`
(logistics `DEPA` at POL) → `ARRIVED` (`ARRI` at POD) → `DELIVERED` (`GTOT` laden at POD
+ picking `done`) ; `CANCELLED` (`state='cancel'`) ; `ON_HOLD` (`credit_hold` flag).
Production progress is simulated by the seed script (picking readiness dates).

## 7. Logistics service (`services/logistics-mock`)
FastAPI + own schema `logistics`. Entities: `shipment` (carrier booking ref, B/L number,
POL, POD, vessel/voyage, mode), `equipment` (ISO 6346 container number, size/type),
`event`. Events follow **DCSA Track & Trace 2.2**:
- `eventType`: SHIPMENT | TRANSPORT | EQUIPMENT; `eventClassifierCode`: PLN | EST | ACT.
- Transport events: `ARRI`, `DEPA` (vessel at POL / transshipment / POD).
- Equipment events: `GTOT` (empty out), `STUF`, `GTIN` (laden in at POL), `LOAD`, `DISC`,
  `GTOT` (laden out at POD), `GTIN` (empty return).
- Shipment events: document milestones such as `ISSU` for B/L issued.
API: `GET /v1/shipments?blNumber=`, DCSA T&T 2.2 `GET /v2/events` with the DCSA query
parameters `transportDocumentReference` (B/L), `carrierBookingReference`, `eventType`,
`transportEventTypeCode`, `equipmentEventTypeCode`, `equipmentReference` (field names and
enums from SwaggerHub `dcsaorg/DCSA_TNT/2.2.0`; DCSA has no `shipmentRef` parameter),
`POST /v1/sim/advance?to=<datetime>` (dev only, moves the simulation clock).
A simulator generates PLN/EST events at seed time and turns them into ACT events as the
clock advances; 8% of voyages get a delay (new EST `ARRI` later than PLN).
ETA shown to buyers = latest EST/ACT `ARRI` at POD.

## 8. Seeding Odoo (`data/seed_odoo.py`)
Input: the transformed Online Retail II values (data.md §2). Steps via JSON-2, batched
(`create` with lists of vals, 200 per call), idempotent through `external_id`-style refs
(`x_seed_ref` field set by the addon on seeded records):
1. Currencies + rates; incoterms; payment terms; sequence prefix.
2. Products (≈1,500 most-sold SKUs, enough variety, faster seeding).
3. Buyers (≈600) + contacts; flags.
4. Orders (≈6,000 over the last 18 months): create → set `date_order` → `action_confirm`.
5. Deliveries: validate pickings for shipped orders; set `carrier_tracking_ref`.
6. Invoices/payments: deposit + balance invoices, payments (5% late, 2% overpaid, 1% partial).
7. Historical credit notes from Online Retail II `C` invoices.
8. Documents registry + generated PDFs; logistics shipments/events for shipped orders.
9. Write `seed_manifest.json`; `make seed` must be reproducible (same counts and refs).
Target seeding time ≤ 15 min on a laptop; also export a Postgres dump
(`data/snapshots/odoo_seed.dump`, git-ignored) so later resets take < 1 min.

## 9. Failure handling
Odoo/logistics timeouts 10 s → typed `Unavailable`; JSON-2 errors mapped to
`NotFound | ValidationError | Unauthorized | Unavailable`; access errors on the integration
user are alerts, never retried. Writes are never auto-retried without first looking up
the idempotency record in the `mcp` schema.
