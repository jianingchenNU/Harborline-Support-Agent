# Bitext robustness, dev/test split: eval report 2026-12-17

Mode: replay, model: `claude-haiku-5-5`

Prompt versions: dev v2 = `classify` 2 (2026-12-17, M3.9 round 2: company paperwork, advertising, notes length) (frozen result `evals/bitext/dev_v2_result.json`, model `claude-haiku-5-5`); dev v3 and test v3 = `classify` 3 (2026-12-17, M3.9 owner ruling: an intent covers its whole topic, `other` and noise narrowed)

The 0.85 threshold applies to the test sample only (suite `bitext-test`, `evals/bitext/test.jsonl`): 0.912, reached. The dev sample (suite `bitext-dev`, `evals/bitext/dev.jsonl`) is the sample the prompt was revised against; it is reported without a threshold.

| | dev v2 | dev v3 | test v3 |
|---|---|---|---|
| Overall | 0.812 | 0.947 | 0.912 |
| Correct of 170 / 170 / 170 | 138 | 161 | 155 |
| invoice_payment_inquiry | 0.45 | 1.00 | 1.00 |
| order_cancellation | 0.45 | 0.90 | 0.90 |
| order_modification | 0.97 | 0.93 | 0.73 |
| order_status | 1.00 | 1.00 | 0.95 |
| other | 0.92 | 0.92 | 0.94 |
| refund_request | 0.83 | 0.97 | 0.97 |

## dev v2: misclassified (32)

| Id | Expected | Got |
|---|---|---|
| `bx-0005` | order_cancellation | invoice_payment_inquiry |
| `bx-0020` | order_modification | other |
| `bx-0031` | order_cancellation | invoice_payment_inquiry |
| `bx-0032` | order_cancellation | other |
| `bx-0033` | order_cancellation | other |
| `bx-0034` | order_cancellation | other |
| `bx-0035` | order_cancellation | customs_duties_inquiry |
| `bx-0036` | order_cancellation | other |
| `bx-0037` | order_cancellation | other |
| `bx-0038` | order_cancellation | other |
| `bx-0039` | order_cancellation | other |
| `bx-0040` | order_cancellation | other |
| `bx-0042` | invoice_payment_inquiry | other |
| `bx-0043` | invoice_payment_inquiry | other |
| `bx-0044` | invoice_payment_inquiry | other |
| `bx-0049` | invoice_payment_inquiry | other |
| `bx-0051` | refund_request | other |
| `bx-0104` | other | auto_reply_or_noise |
| `bx-0105` | other | auto_reply_or_noise |
| `bx-0107` | other | auto_reply_or_noise |
| `bx-0108` | other | auto_reply_or_noise |
| `bx-0112` | invoice_payment_inquiry | other |
| `bx-0113` | invoice_payment_inquiry | other |
| `bx-0114` | invoice_payment_inquiry | payment_details_change |
| `bx-0115` | invoice_payment_inquiry | other |
| `bx-0116` | invoice_payment_inquiry | other |
| `bx-0118` | invoice_payment_inquiry | other |
| `bx-0119` | invoice_payment_inquiry | payment_details_change |
| `bx-0167` | refund_request | invoice_payment_inquiry |
| `bx-0168` | refund_request | order_status |
| `bx-0169` | refund_request | other |
| `bx-0170` | refund_request | invoice_payment_inquiry |

## dev v3: misclassified (9)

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

## test v3: misclassified (15)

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
