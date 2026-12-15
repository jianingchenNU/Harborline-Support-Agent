# Contract — ERP & logistics integration (Odoo 19 + DCSA logistics service)

Status: v1.2 (v1.1 replaced the self-designed `erp-mock`; v1.2 records the M1 verification of
Odoo 19 behaviour, §10)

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
- Image `odoo:19.0-20261203` pinned by digest in `infra/compose.dev.yml` (compose profile
  `erp`; `make up` starts it, `make up-lite` does not), its own database `odoo` on the shared Postgres
  server (separate DB, separate role). Modules: `sale_management`, `stock`, `account`
  (Invoicing), `contacts`, plus our addon `harborline_trade` (`l10n_generic_coa` does not
  exist in the 19.0 image — Odoo logs "invalid module names" — and the chart that `account`
  installs by default posts invoices fine; observed in M1.8). Company currency USD; multi-currency on (EUR, GBP, AUD, …).
- **API:** JSON-2 (`POST /json/2/<model>/<method>`, `Authorization: bearer <api key>`,
  `X-Odoo-Database` header). Body = keyword arguments only, plus the special keys `ids` and
  `context`; private (`_x`) and `@api.private` methods are refused. Do **not** use `/xmlrpc`
  or `/jsonrpc` (deprecated in 19, removed in 22). Client: `erp_gateway.json2.Json2Client`.
- **Integration user** `svc_support_agent` (internal user) with groups `base.group_user`,
  `sales_team.group_sale_salesman_all_leads` (which, through `sale_stock`, can also read/write
  `stock.picking`/`stock.move`) and `account.group_account_invoice` (Billing). It cannot change
  bank accounts, users, or accounting configuration. API key: scope NULL (what JSON-2's bearer
  check accepts), 90-day expiry (the `base.group_user` `api_key_duration`), stored only in
  `.secrets/odoo_api_key` (+ `.expires`); later only commerce-mcp mounts it. Rotation:
  `make odoo-bootstrap` (revokes the previous key). `/readyz` reports `degraded` when the key
  expires in < 14 days and `not_ready` when it is missing or expired.
- **Bootstrap** (`make odoo-bootstrap`, `scripts/odoo_bootstrap.py`): installs the modules
  (`scripts/odoo/modules.txt`), then runs `scripts/odoo/bootstrap_shell.py` in `odoo shell`
  (company currency USD, currencies EUR/GBP/AUD/JPY/BHD active, integration user, API key).
  This uses private ORM methods and therefore runs inside the container, not over JSON-2.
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
| `res.partner.x_lc_capable` (bool, default False) | Buyer may pay by L/C at sight; the buyer's default terms stay in `property_payment_term_id`. Integration user: read-only (write/create need the superuser or `base.group_system`) |
| `res.partner.x_account_flags` (char, comma list) | `vip`, `credit_hold`, `sanctions_review` |
| `sale.order.x_hl_version`, `account.move.x_hl_version` (int) | Version token (§5, §10.1): +1 per changed record per outermost create/write/unlink/copy call (nested core writes and the lazy recomputes they trigger count once); `sale.order.line` create/write/unlink bumps the parent order; new records start at 1; never writable directly |
| `res.partner.x_hl_currency_id` (→ res.currency), `x_hl_incoterm_id` (→ account.incoterms) | Buyer trading currency and default incoterm (`get_buyer`; Community has no plain partner field for either) |
| `account.move.x_hl_refund_kind` (selection credit_note/refund), `x_hl_source_invoice_id` (→ account.move) | Tells cash refunds from credit notes; links a credit note to the invoice it credits without auto-reconciling (§10.7) |
| `res.partner.hl_update_contact(name, phone, function)`, `sale.order.hl_create_return(lines, reason)` | Narrow helpers for writes the least-privilege user's groups cannot do (§10.7) |
| `stock.picking.x_bl_number` (char) | B/L number (§10, `carrier_tracking_ref` is not available: it comes from the delivery module, which we do not install) |
| `x_seed_ref` (char, indexed) on seeded models | Idempotent seeding key (§8) |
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
| Delivery / packing | `stock.picking` (outgoing); `x_bl_number` (addon) = B/L number | Link to logistics shipment; `carrier_tracking_ref` is absent without the delivery module (snapshot) |
| PI | quotation/order report of `sale.order` | registered as `harborline.trade.document` |
| CI | customer invoice `account.move` (`move_type='out_invoice'`) | |
| Paid / balance | invoice `amount_residual`, `payment_state`; `account.payment` | |
| Credit note | `account.move` `move_type='out_refund'`, created directly and linked to the credited invoice by the addon field `x_hl_source_invoice_id` | Not via `account.move.reversal`: posting a `reversed_entry_id` credit note auto-reconciles it (§10.7) |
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
  `OdooAdapter`: the addon's integer `x_hl_version` as a string (§10.1). Not `write_date`:
  writes in one transaction share it, and the API serializes it to whole seconds.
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

Precedence (`erp_gateway.status.derive_order_status`, M1.5; first match wins):
CANCELLED → DELIVERED → ARRIVED → SHIPPED → ON_HOLD → READY_TO_SHIP (picking `assigned` or
`done` without a DEPA yet) → PENDING_DEPOSIT (deposit required and unpaid; never under
"L/C at sight") → IN_PRODUCTION. Only `ACT` events move the status (PLN/EST are forecasts);
a credit hold stops pre-shipment progress but does not hide physical milestones.
ETA/ETD (`erp_gateway.tracking`): ARRI/DEPA at POD/POL — the ACT event if any, else the EST
created last, else the PLN created last.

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
`POST /v1/sim/advance?to=<datetime>` (moves the simulation clock; **disabled by default**, served
only when `LOGISTICS_ENABLE_SIM_ADVANCE=true`, which the dev compose file sets for `make seed`;
the environment name does not decide this).
A simulator generates PLN/EST events at seed time and turns them into ACT events as the
clock advances; 8% of voyages get a delay (new EST `ARRI` later than PLN).
ETA shown to buyers = latest EST/ACT `ARRI` at POD.

## 8. Seeding Odoo (`data/seed_odoo.py`)
Input: the transformed Online Retail II values (data.md §2). Historical bulk seeding runs as
an `odoo shell` script inside the container (it needs private ORM methods such as
`sale.order._create_invoices` and posts thousands of back-dated documents; §10.2). The agent
runtime still reads and writes **only** over JSON-2. Idempotent through `x_seed_ref`
(set by the addon on seeded records), batched (200 records per `create`):
1. Currencies + rates; incoterms; payment terms; sequence prefix.
2. Products (≈1,500 most-sold SKUs, enough variety, faster seeding).
3. Buyers (≈600) + contacts; flags.
4. Orders (≈6,000 over the last 18 months): create → `action_confirm` → **then** write the
   historical `date_order` (`action_confirm` overwrites it with now; §10.3).
5. Deliveries: products are storable (§10.5); confirmation creates the outgoing picking
   (outgoing types are set to manual reservation during the order phase, then restored).
   Historical delivery states are then **written directly** (`stock.picking`/`stock.move`
   `state`, `quantity`, `picked`, `date_done` = first ACT DEPA; READY_TO_SHIP → `assigned`,
   shipped → `done`) with no quants or valuation entries: reservation and validation through
   the ORM cost ≈ 0.8 s per order (profiled, M1.8). Set `x_bl_number`. Live flows (cancel,
   return) still go through the ORM.
6. Invoices/payments: deposit + balance invoices, payments (5% late, 2% overpaid, 1% partial),
   created and posted in chronological order per journal with `invoice_date` set before
   posting; no lock dates during seeding (§10.4).
7. Historical credit notes from Online Retail II `C` invoices.
8. Documents registry + generated PDFs; logistics shipments/events for shipped orders.
9. Write `seed_manifest.json`; `make seed` must be reproducible (same counts and refs).
   Implementation (M1.8): `data/seed_odoo.py` copies the JSONL (and PDFs from
   `data/documents.py`) into the container and runs `scripts/odoo/seed_shell.py`; the
   logistics part runs `logistics_mock.load` and advances the simulation clock to
   `SEED_NOW`; `scripts/odoo_dump.sh` writes the dump + filestore tarball. Generated SO
   numbers start at `SO-2026-10001`; lower numbers are reserved for feature fixtures
   (`tests/fixtures/erp`, seeded on top by `make seed-fixtures` for `make test-odoo`).
   Sale order lines carry no taxes, so seeded totals equal the seed values exactly.
   The seeder runs with context `hl_skip_version` as superuser: `version_scope` is then a
   no-op (no `x_hl_version` bumps, no per-call flush). Only `env.su` honours it, so JSON-2
   callers (never superuser) cannot skip the token (addon tests, M1.8).
Target seeding time ≤ 15 min on a laptop (planning estimate, not a spec requirement; M1.8
measured times are in the changelog); also export a Postgres dump
(`data/snapshots/odoo_seed.dump`, git-ignored) so later resets take < 1 min.

## 9. Failure handling
Odoo/logistics timeouts 10 s → typed `Unavailable`; JSON-2 errors mapped to
`NotFound | ValidationError | Unauthorized | Unavailable`; access errors on the integration
user are alerts, never retried. Writes are never auto-retried without first looking up
the idempotency record in the `mcp` schema.

## 10. Verified Odoo 19 behaviour (M1, researcher against the 19.0 source, 2026-12-11)
1. **`write_date` precision.** Stored as `timestamp` with microseconds (`cr.now()`), but all
   writes in one transaction share the value and `fields.Datetime` serializes to whole
   seconds. It is therefore not a safe version token → the addon adds an integer
   `x_hl_version` on `sale.order` and `account.move` (incremented in `write()`; order-line
   changes bump the parent). Contract test: two writes within the same second give different
   versions. Implementation note (M1.4): core writes the order again inside line operations
   and lazily recomputes `price_unit` after a quantity change, so bumps are collected per
   outermost call, pending recomputes are flushed inside it, and each record is bumped once
   (`harborline_trade/models/version_token.py`).
2. **Private methods.** JSON-2 (`addons/rpc/controllers/json2.py` → `get_public_method`) refuses
   names starting with `_` and `@api.private` methods, e.g. `res.users.apikeys._generate`,
   `sale.order._create_invoices`. Public paths the runtime may use: `action_confirm`,
   `action_cancel`, `account.move.action_post`, `stock.picking.button_validate`, and wizards
   created with `create` + `context={'active_model', 'active_ids'}`:
   `account.move.reversal.refund_moves` (credit note), `account.payment.register`
   `.action_create_payments`, `sale.advance.payment.inv.create_invoices`. Bootstrap and bulk
   seeding run as `odoo shell` scripts (§2, §8).
3. **`action_confirm`** sets `date_order = now`; `date_order` stays writable afterwards, so the
   seeder writes historical dates after confirming.
4. **Accounting sequences.** Posting an earlier-dated move after a later one is not an error
   (the number order just stops following dates), but `_constrains_date_sequence` rejects a
   sequence prefix whose year/month does not match the date. Seeding therefore posts in date
   order per journal, sets `invoice_date` before posting, and sets no lock dates.
5. **Stock.** `type` ∈ {consu, service, combo} plus boolean `is_storable`. A non-storable
   consumable's picking is assigned (`Ready`) immediately at confirmation, so "picking
   waiting" (IN_PRODUCTION, `features/12`) could not be represented. Seeded products are
   therefore **storable** (`type='consu'`, `is_storable=True`): with no stock the picking stays
   `confirmed`/`waiting`; the seeder writes READY_TO_SHIP and shipped states directly (§8 step 5).
6. **Fields** verified in `contracts/odoo-fields.snapshot.json` (18 models, taken over JSON-2
   as `svc_support_agent`). Only mismatch with §4: `stock.picking.carrier_tracking_ref`
   (delivery module) → addon field `x_bl_number`.
7. **Least privilege vs. two writes** (M1.5). `stock.return.picking` needs
   `stock.group_stock_user`, and writing `res.partner` needs `base.group_partner_manager`;
   neither group is granted (Partner Manager would also widen bank/partner access). The addon
   instead offers `res.partner.hl_update_contact` (contacts only; name/phone/function only)
   and `sale.order.hl_create_return` (done outgoing picking; per SKU, non-cancelled earlier
   returns + this request ≤ delivered); both require
   the salesman group and a required keyword `buyer_id` (the acting buyer's company partner id,
   looked up by the adapter from `buyer_id` ref); the record must belong to that buyer's
   commercial partner or the helper raises `AccessError`, because the sudo write would otherwise
   bypass buyer scoping. They then write with sudo. Credit notes are created directly as
   `out_refund` linked to the credited invoice by the addon field `x_hl_source_invoice_id`
   (M1.8: `reversed_entry_id` would auto-reconcile the credit note against the invoice on
   post — `account_move.py` `_post` → `_reconcile_reversed_moves` — which would count credits
   as payments and leave nothing for a cash refund to pay. Re-checked on owner request (M1.8,
   researcher, 19.0 source): the `account.move.reversal` refund mode only creates a *draft* with
   `reversed_entry_id` (`account_move.py:5555`); posting reconciles unconditionally (`:5785`,
   `:5834`; context `move_reverse_cancel` only affects cash-basis entries), and no flag or mode
   disables it. The only escape — post first, then write `reversed_entry_id` — is an unverified
   workaround on core internals, so the custom link stays); no `sale_line_ids`, so invoiced
   quantities are untouched. An order's invoices are found by `invoice_origin` = SO number.
   Cash refunds add `account.payment.register.action_create_payments`; after both,
   the adapter writes `{}` on the order to bump `x_hl_version`. `action_cancel` opens no wizard
   in 19.0 (UserError only when the order is locked).
