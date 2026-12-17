# Eval report 2026-12-17

Mode: record, model: `claude-haiku-5-5`

Prompt versions: `classify` 3 (2026-12-17, M3.9 owner ruling: an intent covers its whole topic, `other` and noise narrowed)

Ledger: run 20261217T074128Z-718bfd 79738 micro-USD, phase M3 204522, project 204522

| Suite | Cases | Passed | Failures | Cassette misses |
|---|---|---|---|---|
| bitext-dev | 170 | 161 | 0 | 0 |

## bitext-dev: accuracy

Overall accuracy: 0.947 (161 of 170), no threshold (reported only).

| Expected intent | Accuracy |
|---|---|
| invoice_payment_inquiry | 1.00 |
| order_cancellation | 0.90 |
| order_modification | 0.93 |
| order_status | 1.00 |
| other | 0.92 |
| refund_request | 0.97 |

### bitext-dev: misclassified

| Id | Expected | Got |
|---|---|---|
| `bx-0005` | order_cancellation | invoice_payment_inquiry |
| `bx-0040` | order_cancellation | other |
| `bx-0051` | refund_request | other |
| `bx-0102` | other | contact_update |
| `bx-0104` | other | auto_reply_or_noise |
| `bx-0105` | other | auto_reply_or_noise |
| `bx-0107` | other | auto_reply_or_noise |
| `bx-0143` | order_modification | contact_update |
| `bx-0146` | order_modification | contact_update |
