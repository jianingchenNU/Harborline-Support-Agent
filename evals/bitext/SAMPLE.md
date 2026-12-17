# Bitext robustness sample: source, licence and how it was drawn

`sample.jsonl` in this directory holds 170 customer utterances taken unchanged from the
**Bitext Customer Support LLM Chatbot Training Dataset**, published by Bitext
(https://www.bitext.com).

- Source: Hugging Face dataset `bitext/Bitext-customer-support-llm-chatbot-training-dataset`,
  https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset
- File: `Bitext_Sample_Customer_Support_Training_Dataset_27K_responses-v11.csv` at dataset
  revision `430d1a89bd93bd1fa23c16f29dd53e73f0087443` (26,872 rows, 27 intents; columns `flags`,
  `instruction`, `category`, `intent`, `response`), sha256
  `6f81102b0100b97b8468eb04368033a23206bf1fde9d53500d5806ec1001a434` (pinned in
  `data/sources.yaml`).
- Licence: **CDLA-Sharing-1.0** (Community Data License Agreement – Sharing – Version 1.0),
  https://cdla.dev/sharing-1-0/ . The dataset card declares `license: cdla-sharing-1.0`
  (checked 2026-12-16; `data/licenses/REPORT.md`, entry D2).
- Attribution: the utterances are © Bitext and are redistributed here under the same licence,
  CDLA-Sharing-1.0, with this notice. `sample.jsonl` (the fields `utterance` and
  `bitext_intent`) is therefore itself licensed under CDLA-Sharing-1.0; the fields `id` and
  `expected` were added by this project. This is the project's reading of the licence, not
  legal advice.
- Drawn on 2026-12-16 with seed 20261216, 10 utterances per mapped Bitext intent
  (`evals/bitext/sample.py`: `SEED`, `PER_INTENT`, `INTENT_MAP`).

The full dataset is not committed (`data/raw/` is git-ignored). Only the `instruction` and
`intent` columns of the sampled rows are used; the `response`, `flags` and `category` columns
are not redistributed.

## What is in the sample

| Bitext intent | Harborline intent (expected) | Utterances |
|---|---|---|
| cancel_order | order_cancellation | 10 |
| change_order | order_modification | 10 |
| change_shipping_address | order_modification | 10 |
| check_cancellation_fee | order_cancellation | 10 |
| check_payment_methods | invoice_payment_inquiry | 10 |
| check_refund_policy | refund_request | 10 |
| contact_customer_service | other | 10 |
| contact_human_agent | other | 10 |
| delivery_period | order_status | 10 |
| get_refund | refund_request | 10 |
| newsletter_subscription | other | 10 |
| payment_issue | invoice_payment_inquiry | 10 |
| registration_problems | other | 10 |
| review | other | 10 |
| set_up_shipping_address | order_modification | 10 |
| track_order | order_status | 10 |
| track_refund | refund_request | 10 |

Total: 170 utterances over 17 Bitext intents. Per expected Harborline intent:

| Harborline intent | Utterances |
|---|---|
| invoice_payment_inquiry | 20 |
| order_cancellation | 20 |
| order_modification | 30 |
| order_status | 20 |
| other | 50 |
| refund_request | 30 |

## Why 170 and not 200

eval.md §2 and changelog v1.1.5 plan 200 utterances (10 per mapped intent). data.md §4 names
17 Bitext intents that map to exactly one Harborline intent; those are the map, which gives
17 × 10 = 170. Left out, pending an owner ruling:

- `delivery_options`, `get_invoice`, `check_invoice`, `complaint`: data.md §4 gives two
  Harborline targets for each and asks for a manual relabel, so there is no 1:1 expected label.
- "account intents": data.md §4 does not enumerate them (candidates in the dataset:
  `create_account`, `delete_account`, `edit_account`, `switch_account`, `recover_password`,
  `place_order`); they would map to `other`.

The `wants_human` flag that data.md §4 notes for `contact_human_agent` and
`contact_customer_service` is not evaluated; both are expected as `other`.

## How it was drawn

1. `uv run python data/download.py bitext` fetches the pinned CSV into `data/raw/bitext/` and
   verifies the sha256. The file is read as CSV text only.
2. Rows are dropped before sampling when the utterance is blank, longer than 500 characters,
   or contains an e-mail address, a URL or a credential-like pattern. In this revision no row
   was dropped by these rules (26,872 of 26,872 eligible).
3. Per mapped intent the distinct utterances are sorted and 10 are drawn with
   `random.Random("20261216:<intent>")`; an utterance that occurs under more than one mapped
   intent is left out. The result is ordered by intent, then utterance, and numbered
   `bx-0001`…`bx-0170`.
4. `uv run python -m evals.bitext.sample` rewrites `sample.jsonl`; with the same CSV and seed
   the output is byte-identical.

Placeholders of the dataset such as `{{Order Number}}` are kept as they are. Changing the
seed, the map or the filters changes the requests and therefore needs a new recording
(`make test-live SUITE=bitext`).
