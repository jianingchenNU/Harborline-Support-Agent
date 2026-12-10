# Contract — `commerce-mcp` tools

Server: `services/commerce-mcp`, MCP spec revision 2026-07-28, Streamable HTTP at `/mcp`.
Every call carries `_meta.acting_buyer_id` (set by the worker from the verified sender, never
from email text). The server rejects any entity not owned by that buyer with `NotFound`
(not `Forbidden`, to avoid existence leaks).

Common error shape (tool result `isError=true`, structured content):
```json
{"error": {"type": "NotFound|Conflict|PolicyRejected|Unauthorized|Unavailable|ValidationError",
           "message": "…", "retryable": false, "details": {}}}
```

Money: `{"amount_minor": 124000, "currency": "USD"}`. Dates: ISO-8601 UTC.

## Read tools (tier R0)

| Tool | Input | Output (projection) |
|---|---|---|
| `find_contact_by_email` | `email` | `contact_id, buyer_id, name, role, verified` |
| `get_buyer_profile` | — (uses acting buyer) | `buyer_id, company, country, currency, payment_terms, default_incoterm, account_flags[]` |
| `list_orders` | `status?`, `since?`, `limit≤20` | `[ {so_no, po_no, status, total, created_at} ]` |
| `get_order` | `ref` (SO or PO number) | `so_no, po_no, status, incoterm, lines[{sku, desc, qty, unit_price}], totals, paid, refunded, version, milestones` |
| `get_shipment_tracking` | `so_no` | `mode, carrier, bl_no, container_nos[], pol, pod, etd, eta, status, events[{eventType, eventCode (DCSA, e.g. DEPA/ARRI/LOAD/DISC/GTOT), classifier (PLN/EST/ACT), location, at}]` — from logistics-mock |
| `get_invoice` | `invoice_no` or `so_no` | `type(PI/CI), number, amount, due_date, paid_amount, status` |
| `list_documents` | `so_no` | `[ {doc_id, type(PI,CI,PL,BL_COPY,COO,TEST_REPORT), issued_at} ]` |
| `get_product` | `sku` | `sku, description, hs_code, moq, carton_qty, certifications[], materials` |
| `search_products` | `query`, `limit≤10` | `[ {sku, description} ]` |
| `get_claims` | `so_no` | `[ {claim_id, type, status, amount, opened_at} ]` |
| `get_refund_history` | `so_no` | `[ {refund_id, kind(refund|credit_note), amount, status, created_at} ]` |
| `get_fx_rate` | `from, to, date?` | `rate, as_of` |

## Write tools

| Tool | Tier | Input (beyond `idempotency_key`) | Notes |
|---|---|---|---|
| `send_document` | R1 | `so_no, doc_type, to_contact_id` | Only issued docs; only to verified contacts of the buyer |
| `create_claim` | R1 | `so_no, type(damage|shortage|wrong_item|quality), lines[{sku, qty_affected}], description, evidence_uris[]` | Opens record; no money |
| `request_order_change` | R2 | `so_no, expected_version, changes[{sku, new_qty}] | {ship_to}` + `approval_token?` | Rejected after `READY_TO_SHIP` |
| `cancel_order` | R2 | `so_no, expected_version, reason_code` + `approval_token?` | Fee computed server-side from policy |
| `create_rma` | R2 | `so_no, expected_version, lines[], reason_code` + `approval_token?` | |
| `update_contact` | R2 | `contact_id, fields{name, phone, role}` + `approval_token` | Email address changes not allowed via tool |
| `issue_credit_note` | R3 | `so_no, expected_version, amount, reason_code, claim_id?` + `approval_token?` | |
| `issue_refund` | R3 | `so_no, expected_version, amount, method(original_method), reason_code, claim_id?` + `approval_token?` | |

**Server-side checks for every write** (in one DB transaction):
1. Schema validation; buyer ownership.
2. `expected_version == current version` else `Conflict` (includes current version).
3. Idempotency: if key seen with same payload hash → return original result;
   different payload → `ValidationError(idempotency_key_reuse)`.
4. Token rule: if tier ≥ R2 and the server-side policy re-evaluation does not return
   `auto_approve` within the L3 band, a token is required. Token must verify (Ed25519),
   be unexpired, match `action_type, entity_id, amount, currency, ticket_id`, and its `jti`
   must not be in `approval_token_uses`; insert `jti` atomically.
5. Invariants: `refunded + credit_noted + amount ≤ paid`; currency equals order currency.
6. Append to `mcp.write_audit`.

Implementation note (v1.1): steps 2–3 run inside a per-order Postgres advisory lock in the
`mcp` schema; the version is Odoo's `write_date` (see `erp-integration.md §5`). Writes then
call Odoo through `ErpGateway` (e.g. `issue_credit_note` → `account.move.reversal` →
`out_refund`; `issue_refund` → credit note + outbound `account.payment`).

## Explicitly absent capabilities
`change_company_bank_details`, `change_contact_email`, `create_buyer`, `raw_sql`,
`apply_discount` — these must not exist. A BDD scenario asserts the tool list.

## Internal (non-MCP) agent tools
`kb_search(query, lang?, top_k≤6)` → chunks with ids, doc titles, versions, scores.
`ticket_history(ticket_id)` → prior messages summary + prior actions.
