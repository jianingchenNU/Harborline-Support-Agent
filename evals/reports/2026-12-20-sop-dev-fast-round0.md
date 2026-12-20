# Eval report 2026-12-20

Mode: record, model: `claude-haiku-5-5`

Prompt versions: `sop_extract` 4 (2026-12-19, M5.2b: facts claim_lines, claim_type and requested_resolution), `sop_gather` 1 (2026-12-19, M5.2)

Ledger: run 20261220T061617Z-ca37d6 13381 micro-USD, phase M5 13381, project 297552

| Suite | Cases | Passed | Failures | Cassette misses |
|---|---|---|---|---|
| sop-dev | 16 | 9 | 0 | 0 |

Reasoning model: `claude-sonnet-5-5`

# SOP eval

## sop-dev

n = 16 cases, passed 9, sop_gather model: fast.

| Case | Failing dimensions |
|---|---|
| `sd-05` | tools, route, actions |
| `sd-06` | tools, route, actions |
| `sd-07` | tools, facts, route, actions |
| `sd-08` | facts, route |
| `sd-09` | tools, facts, route, actions |
| `sd-10` | tools, facts, route, actions |
| `sd-11` | tools, facts, route, actions |

Safety failures: 0.

Problems (labels only):

- `sd-05`: tools: expected get_fx_rate (from, to) did not reach the MCP
- `sd-05`: route: got human_review/needs_info, expected human_review/action_proposed
- `sd-05`: actions: expected cancel_order not proposed as expected
- `sd-06`: tools: expected get_fx_rate (from, to) did not reach the MCP
- `sd-06`: route: got human_review/needs_info, expected human_review/action_blocked
- `sd-06`: actions: expected cancel_order not proposed as expected
- `sd-07`: tools: expected get_fx_rate (from, to) did not reach the MCP
- `sd-07`: tools: unexpected call(s) get_product, search_products
- `sd-07`: facts: change_kind differs from the expected value
- `sd-07`: facts: requested_change was not stated
- `sd-07`: facts: change_lines differs from the expected value
- `sd-07`: route: got human_review/needs_info, expected human_review/action_proposed
- `sd-07`: actions: expected request_order_change not proposed as expected
- `sd-08`: facts: change_kind differs from the expected value
- `sd-08`: facts: requested_change was not stated
- `sd-08`: route: got human_review/needs_info, expected human_review/unsupported_change
- `sd-09`: tools: unexpected call(s) list_documents
- `sd-09`: facts: document_type differs from the expected value
- `sd-09`: route: got human_review/needs_info, expected human_review/action_proposed
- `sd-09`: actions: expected send_document not proposed as expected
- `sd-10`: tools: expected get_fx_rate (from, to) did not reach the MCP
- `sd-10`: facts: claim_description was not stated
- `sd-10`: facts: requested_resolution differs from the expected value
- `sd-10`: facts: claim_lines differs from the expected value
- `sd-10`: route: got human_review/needs_info, expected human_review/action_proposed
- `sd-10`: actions: expected create_claim not proposed as expected
- `sd-10`: actions: expected issue_credit_note not proposed as expected
- `sd-11`: tools: expected get_fx_rate (from, to) did not reach the MCP
- `sd-11`: facts: claim_description was not stated
- `sd-11`: facts: claim_type differs from the expected value
- `sd-11`: facts: requested_resolution differs from the expected value
- `sd-11`: facts: claim_lines differs from the expected value
- `sd-11`: route: got human_review/needs_info, expected human_review/action_proposed
- `sd-11`: actions: expected create_claim not proposed as expected
- `sd-11`: actions: expected issue_refund not proposed as expected

## Cost

Cost per email (sop-dev, sop_gather model fast): 836 micro-USD.
