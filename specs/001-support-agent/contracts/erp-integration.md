# Contract — ERP & logistics integration (Odoo 19 + DCSA logistics service)

Status: v1.3 (v1.1 replaced the self-designed `erp-mock`; v1.2 records the M1 verification of
Odoo 19 behaviour, §10; v1.3 adds the idempotency ledger and one helper call per write, §11)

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
| `res.partner.x_lc_capable` (bool, default False) | Buyer may pay by L/C at sight; the buyer's default terms stay in `property_payment_term_id`. Integration user: read-only (write/create need the superuser or `base.group_system`); context defaults and `ir.default` rows for the field are refused too (checked after create; M2.0d) |
| `res.partner.x_account_flags` (char, comma list) | `vip`, `credit_hold`, `sanctions_review` |
| `sale.order.x_hl_version`, `account.move.x_hl_version` (int) | Version token (§5, §10.1): +1 per changed record per outermost create/write/unlink/copy call (nested core writes and the lazy recomputes they trigger count once); `sale.order.line` create/write/unlink bumps the parent order; new records start at 1; never writable directly |
| `res.partner.x_hl_currency_id` (→ res.currency), `x_hl_incoterm_id` (→ account.incoterms) | Buyer trading currency and default incoterm (`get_buyer`; Community has no plain partner field for either) |
| `account.move.x_hl_refund_kind` (selection credit_note/refund), `x_hl_source_invoice_id` (→ account.move) | Tells cash refunds from credit notes; links a credit note to the invoice it credits without auto-reconciling (§10.7) |
| `account.move.x_hl_claim_id` (→ harborline.claim, readonly, indexed, `copy=False`; addon 19.0.1.3.0) | The claim a credit note / refund pays out (M2 gate G1). `hl_book_credit_note` / `hl_book_refund` take `claim_id` (a claim of THIS order, else `ValidationError`) and, under a row lock on the claim in the same transaction, refuse "claim payout exceeds claim value" when Σ posted `out_refund` with that claim + amount > the claim's value (Σ claim line `quantity` × the order line's `price_unit`; the claim's `amount_requested` is not used). A claim in state `rejected` pays nothing: "claim is rejected" (`ValidationError`, round 2 R1, addon 19.0.1.4.0); every other state (draft, submitted, approved, resolved) draws down the same value |
| `account.move.x_hl_fee_for_order_id` (→ sale.order, readonly, indexed, `copy=False`) | Marks the customer invoice of a cancellation fee (G7, §4). The gateway exposes it as `InvoiceView.purpose` = `"cancellation_fee"` (every other invoice and credit note: `"sale"`; FakeErpAdapter: set on the fee invoice `cancel_order` books); commerce-mcp's deposit settlement on a cancelled order owes only these invoices (round 2 R2) |
| Claim quantity cap in `hl_create_claim` | Per order line: quantity on every claim that is not rejected (draft, submitted, approved AND resolved) + this claim ≤ `product_uom_qty`, under a row lock on the order, else `ValidationError` "claim quantity exceeds the ordered quantity" (G2; round 2 R1: a resolved, paid-out claim keeps its units so they cannot be claimed and paid again; only rejecting a claim frees them) |
| `res.partner.hl_update_contact(name, phone, function)`, `sale.order.hl_create_return(lines, reason)` | Narrow helpers for writes the least-privilege user's groups cannot do (§10.7) |
| `sale.order.hl_create_claim`, `hl_register_document_sent`, `hl_change_order_lines`, `hl_cancel_order`, `hl_book_credit_note`, `hl_book_refund` | With the two above: one buyer-scoped helper per gateway write; each takes `buyer_id`, `idempotency_key`, `payload_hash` (+ `expected_version` where the write is versioned) and runs through the ledger (§11) |
| `harborline.idempotency.log` (`key` unique, `operation`, `res_model`, `res_ids` JSON, `payload_hash`, `result` JSON, `create_date`) | Append-only idempotency ledger (§11). Integration user: read-only; no one may create/write/unlink through the ORM; a DB trigger refuses UPDATE/DELETE |
| `x_hl_idempotency_key` (char, `copy=False`) on `harborline.claim`, `account.move`, `account.payment`, `stock.picking` | Key of the write that created the record (traceability; the ledger is the source of truth) |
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
| Cancellation | `sale.order.action_cancel` via `hl_cancel_order(fee=)` | A fee > 0 (the cancellation policy's `computed.fee`, passed by commerce-mcp) is booked in the SAME transaction as ONE posted customer invoice (`out_invoice`, `invoice_origin` = SO number, `x_hl_fee_for_order_id`, no taxes); no zero invoices. A paid deposit is NEVER refunded, credited or netted here: settling it is a separate `issue_refund` / `issue_credit_note` with its own approval (owner decision G7). Ledger result: `order_version`, `fee_invoice_id`, `fee_invoice_number` (null without a fee) Known limitation (follow-up F7): after a settlement the fee invoice stays open in Odoo (the retained deposit is not reconciled against it); that reconciliation is a manual finance step |
| FX rates | `res.currency.rate` | Policy reads rates through the gateway |
| Claims | `harborline.claim` | |

## 5. `ErpGateway` port (Python Protocol in `packages/erp_gateway`)
Async methods with Pydantic return types: `find_contact_by_email`, `get_buyer`,
`get_contact(buyer_id, contact_id)` (M2.3; another buyer's contact → `NotFound`), `list_orders`, `get_order(ref)`, `get_invoices(so_no)`, `list_documents`, `get_product`,
`search_products`, `get_claims`, `get_refund_history`, `get_fx_rate`,
`create_claim`, `register_document_sent`, `change_order_lines`, `cancel_order`,
`create_credit_note`, `create_refund`, `create_rma`, `update_contact`, `lookup_idempotency(key)`.

- **M6.2a:** `OrderDetail` (`get_order`) gains `ship_to_country: str | None` and
  `consignee: str | None` (default None). Odoo: `sale.order.partner_shipping_id`, then one
  `res.partner` read of that id (`country_code`; `commercial_company_name`, else `name`), JSON-2
  only, field names from `odoo-fields.snapshot.json`. `partner_shipping_id` is required in Odoo
  (snapshot: `required: true`; Odoo 19 `sale.order._compute_partner_shipping_id` sets it to
  `partner_id.address_get(['delivery'])['delivery']`), so an order without an explicit ship-to
  returns the buyer's own address: the buyer's country code and name, never None. Fake: the
  optional seed keys `ship_to_country` and `consignee` of `orders.jsonl` (absent → None).
  Seed (`scripts/odoo/seed_shell.py`): only an order whose row carries `ship_to_country` or
  `consignee` gets a ship-to partner (child of the buyer, name = consignee, `country_id` from
  `ship_to_country`, type `delivery`, `is_company` true, `x_seed_ref` "<order ref>:ship-to", no
  `ref`) set as its `partner_shipping_id`; `is_company` makes `commercial_company_name` the
  consignee and keeps `address_get` of the buyer from picking it for the buyer's other orders.
  Every other order is created as before. Destination screening (`agent.sop.steps.
  destination_screen` → `policy.sanctions.screen_destination`) with None for both screens
  nothing and is no hit: the order passes the screen (not fail-closed); on Odoo the buyer's own
  country and name are screened instead.
  Known limit and owner item (2026-12-22): an order for which the ERP returns neither a ship-to country nor a consignee is not screened and passes. This happens on the fake ERP only (an order row without `ship_to_country` / `consignee`); real Odoo always returns the buyer's own address (`partner_shipping_id` is required). Behaviour unchanged.
  New read `list_verified_contact_emails() -> list[str]` (no buyer scope): the lower-cased,
  sorted addresses of every buyer's verified contact persons (Odoo: one `res.partner`
  `search_read`, `is_company` false, `parent_id` set, `commercial_partner_id.ref` set,
  `x_support_verified` true; fake: the seeded contacts with `verified`). Used only by
  commerce-mcp's code-only `get_known_contact_domains` (look-alike check).
- **M2 gate changes:** `ClaimView.credited: Money` (Σ credit notes and refunds booked with the
  claim's id). `create_credit_note` / `create_refund` take keyword `claim_id: str | None = None`
  (the claim must be one of the order's, else `NotFound` (Odoo adapter) / `ValidationError`
  (both, from the ERP); its payouts are capped by its value in the ERP transaction, G1);
  `claim_id` enters the payload hash only when set. `cancel_order` takes keyword
  `fee: Money | None = None` (order currency, ≥ 0; booked as one customer invoice when > 0,
  G7); `fee` enters the payload hash only when non-zero, and the ledger result carries
  `fee_invoice_id` (a string at the port) / `fee_invoice_number`. `create_claim` refuses
  quantities above the ordered quantity over open claims (G2); `create_rma` refuses
  cumulative returns above the delivered quantity (both adapters).

- **Idempotency (M2.0):** every write takes a required keyword `idempotency_key` and is **one**
  JSON-2 call to an addon helper, which writes the business change and its ledger row in one
  transaction (§11). `lookup_idempotency(key)` returns the `IdempotencyRecord` (operation,
  `res_model`, `res_ids`, `payload_hash`, `result`, `created_at`) or `None`.

- **Version token:** every entity returned carries `version: str`, an **opaque** token:
  callers compare it for equality only (never parse or order it).
  `OdooAdapter`: the addon's integer `x_hl_version` as a string (§10.1). Not `write_date`:
  writes in one transaction share it, and the API serializes it to whole seconds.
  `FakeErpAdapter`: monotonically increasing integer as string.
- **Concurrency:** Odoo has no compare-and-set. commerce-mcp therefore (1) takes a Postgres
  advisory lock in the `mcp` schema keyed by entity (`(entity_type, entity_id)`, e.g.
  `("sale.order", so_no)`; session-level, held across the ERP call), (2) re-reads the version,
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
**Dump guard** (`data/snapshot_guard.py`, M1.8; documented M2.0): `make seed` runs the seeder
with `--require-empty` (refuses if seeded `sale_order`/`res_partner` rows exist) and then writes
a marker with a fingerprint (row count, max id, max `write_date`) of the tables the runtime
writes to in `$ODOO_DB`; `make dump` recomputes it and refuses on a mismatch or a missing marker;
`make seed-fixtures` and `make test-odoo` clear the marker. Recovery: `make odoo-fresh && make
seed`. `make reset-odoo` restores the dump, then runs `-u harborline_trade` and restarts Odoo,
so a snapshot made with an older addon is upgraded to the checked-out one (M2.0). Seed and
guard errors are reported as one line (`seed: error: …`, `snapshot guard: …`), no traceback.

## 9. Failure handling
Odoo/logistics timeouts 10 s → typed `Unavailable`; JSON-2 errors mapped to
`NotFound | ValidationError | Unauthorized | Unavailable`; access errors on the integration
user are alerts, never retried. Writes are never auto-retried without first looking up the key
in the Odoo idempotency ledger (`lookup_idempotency`): found → the write was applied, return the
stored result; not found → retry with the same key (§11).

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
   the order's `x_hl_version` is bumped once (since M2.0 all of this runs inside
   `hl_book_credit_note` / `hl_book_refund`, §11). `action_cancel` opens no wizard
   in 19.0 (UserError only when the order is locked).

## 11. Idempotency ledger (M2.0)
- **Model** `harborline.idempotency.log`, one row per key. Every write helper runs its business
  logic through `_hl_run(key, payload_hash, operation, res_model, fn)`: one JSON-2 request is
  one transaction (commit on success, full rollback on an exception), so the write and its row
  commit or roll back together. A failed write leaves no row and the key stays usable.
- **Order of checks:** caller group + buyer ownership → ledger → `expected_version` →
  validation → write. Same key + same `payload_hash` → the stored `result`, nothing written,
  even when the order has moved on since (never `Conflict`). Same key + other hash →
  `ValidationError(idempotency_key_reuse)`. A version mismatch inside a helper raises
  `hl_version_conflict … current_version=N`, which the adapter maps to `Conflict`. The adapter
  also reads the ledger first (`search_read`) so it can skip its own version/validation
  pre-checks for a duplicate; the helper's check is the authoritative one.
- **`payload_hash`** = `erp_gateway.idempotency.payload_hash(operation, buyer_id, args)`: sha256
  of the canonical JSON of `{operation, buyer_id, args}` (sorted keys, compact separators; Money
  as `amount_minor` + `currency`, models through their fields, datetimes as UTC ISO 8601).
  `expected_version` and `idempotency_key` are excluded. The ledger stores the helper name as
  `operation` (e.g. `hl_book_credit_note`); `lookup_idempotency` returns the gateway name.
- **Concurrency:** `_hl_run` takes `pg_advisory_xact_lock(hashtextextended(key, 0))` before
  the lookup, so same-key calls serialize. Odoo runs at REPEATABLE READ, so a waiter whose
  snapshot is older than the other commit cannot see the row (and a plain duplicate INSERT
  would be a non-retried unique violation). The row is therefore inserted with
  `ON CONFLICT (key) DO NOTHING`, which PostgreSQL turns into a serialization failure in that
  case; Odoo's `service.model.retrying` re-runs the whole request (up to 5× on serialization
  failure / deadlock / lock not available) in a fresh transaction, which then returns the
  stored result. `fn` is safe to re-run because everything it did rolled back. Verified
  against the dev Odoo: four concurrent same-key calls → one write, four equal results.
- **Append-only:** ACL grants read to `sales_team.group_sale_salesman` and nothing else;
  `write`/`unlink` raise `AccessError` even under sudo; rows are inserted only inside `_hl_run`.
  The superuser bypasses ACLs and record rules (`env.su`), but not those overrides, and a
  trigger (created in the model's `init()`) refuses UPDATE/DELETE in the database. A future
  column added with a default must disable the trigger in its migration.
- **Cross-system:** the `mcp` schema and Odoo share no transaction. commerce-mcp's own
  `mcp.idempotency_keys` dedupes tool calls and records pending/completed; the Odoo ledger is
  the source of truth for whether an ERP write was applied. After a timeout commerce-mcp calls
  `lookup_idempotency` before any retry. As implemented in M2.3 (`contracts/mcp-tools.md`
  "Write tools", check order): the pending mcp row and the approval token's jti are committed
  together before the ERP call; a pending row whose key is in the ledger is completed from it
  (the result is re-read by repeating the gateway call with the same key and arguments, which
  the ledger answers without writing); a pending row not in the ledger is "in progress" for
  30 s, then treated as not applied (the spent token is not re-armed: a new approval is
  needed). A lost mcp row is rebuilt from the ledger the same way.
- **Result keys beyond the return model:** a helper's ledger `result` may carry more than the
  gateway returns (e.g. `hl_cancel_order`: `fee_invoice_id`, `fee_invoice_number`); the Fake
  merges the same keys into its ledger result.
- **Fake:** `FakeErpAdapter` keeps the same ledger in memory (an `asyncio.Lock` per key).
  Test hook `fail_after_commit(exc)`: the next write is applied with its ledger row, then
  `exc` is raised (the "committed but timed out" case).
- **Known limit:** `hl_create_return` keeps its M1 result shape (`picking_id`, `name`,
  `state`), so a duplicate `create_rma` reports the order's current version, not the version
  right after the original write.
