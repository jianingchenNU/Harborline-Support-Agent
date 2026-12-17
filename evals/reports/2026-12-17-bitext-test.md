# Eval report 2026-12-17

Mode: record, model: `claude-haiku-5-5`

Prompt versions: `classify` 3 (2026-12-17, M3.9 owner ruling: an intent covers its whole topic, `other` and noise narrowed)

Ledger: run 20261217T074512Z-201283 79649 micro-USD, phase M3 284171, project 284171

| Suite | Cases | Passed | Failures | Cassette misses |
|---|---|---|---|---|
| bitext-test | 170 | 155 | 0 | 0 |

## bitext-test: accuracy

Overall accuracy: 0.912 (155 of 170), threshold 0.85.

| Expected intent | Accuracy |
|---|---|
| invoice_payment_inquiry | 1.00 |
| order_cancellation | 0.90 |
| order_modification | 0.73 |
| order_status | 0.95 |
| other | 0.94 |
| refund_request | 0.97 |

### bitext-test: misclassified

| Id | Expected | Got |
|---|---|---|
| `bt-0022` | order_modification | contact_update |
| `bt-0031` | order_cancellation | other |
| `bt-0034` | order_cancellation | other |
| `bt-0060` | refund_request | other |
| `bt-0085` | order_status | other |
| `bt-0104` | other | auto_reply_or_noise |
| `bt-0106` | other | auto_reply_or_noise |
| `bt-0137` | other | auto_reply_or_noise |
| `bt-0141` | order_modification | contact_update |
| `bt-0143` | order_modification | contact_update |
| `bt-0144` | order_modification | contact_update |
| `bt-0145` | order_modification | other |
| `bt-0147` | order_modification | contact_update |
| `bt-0149` | order_modification | contact_update |
| `bt-0150` | order_modification | other |
