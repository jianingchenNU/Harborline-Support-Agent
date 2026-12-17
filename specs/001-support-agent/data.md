# Data Plan — seed data, test data, evaluation data

No single public dataset covers B2B export support end-to-end, so the system is seeded by
**combining real transactional data with public support-dialog datasets, then adapting
them to the Harborline scenario with controlled synthetic generation.** Raw data is never
committed; `data/` holds download + transform scripts with pinned versions and checksums.

> Before M1, the coding agent must run `data/licenses/check.py`, which records each
> dataset's license file/card text into `data/licenses/REPORT.md`. Verify the ones marked
> "verify" yourself. Do not redistribute derived data publicly unless the license allows it.

## 1. Sources

| # | Dataset | What it gives us | How we use it | License |
|---|---|---|---|---|
| D1 | **UCI Online Retail II** (id 502) — ≈1.07M invoice lines, Dec 2009–Dec 2011, UK-based non-store giftware seller, many wholesale customers in many countries | Real SKUs, descriptions, prices, quantities, customer ids, countries, invoice patterns, cancellations (`C` invoices) | **Seed values only** (not a schema): catalog, buyers, orders, order lines, cancellation invoices → historical credit notes; loaded into Odoo 19 | CC BY 4.0 (attribute) |
| D2 | **Bitext customer-support LLM training set** (HF `bitext/Bitext-customer-support-llm-chatbot-training-dataset`) — ≈26.9k utterances, 27 intents, with linguistic-variation flags | Intent-labeled utterances with typos, colloquial, polite, etc. variations | Classifier few-shot pool + robustness eval after mapping to our taxonomy (§4) | CDLA-Sharing-1.0 |
| D3 | **Customer support tickets** (HF `Tobi-Bueck/customer-support-tickets`) — email-style tickets with subject, body, answer, type, queue, priority, language (en/de), tags | Realistic email length/structure, German emails, priority/queue labels | Email-style rewriting templates, priority/urgency eval, German-language robustness | verify on dataset card |
| D4 | **ABCD — Action-Based Conversations Dataset** (ASAPP, NAACL 2021) — 10k+ human-to-human dialogues, 55 intents, agent guidelines and action sequences | How real agents follow multi-step guidelines (verify identity → check eligibility → act) | Template for SOP YAML structure; action-sequence eval ideas (Action State Tracking); multi-turn chat scenarios | verify repo LICENSE |
| D5 | **τ²-bench (retail domain)** (Sierra Research) — simulated user, policy doc, tools, DB-state evaluation; use the τ²-bench-Verified task fixes where available | Standard benchmark for policy-following tool agents | External benchmark for our agent loop configuration (eval.md §5) | verify repo LICENSE |
| D6 | **Harborline KB (authored)** | Policies, SOP explanations, Incoterms/customs guide, product spec sheets | RAG corpus; written by us (LLM-drafted, human-reviewed), see `kb-outline/` | own |
| D7 | **Harborline golden tickets (authored)** | Labeled end-to-end test cases with expected DB state | Main eval + BDD fixtures | own |

## 2. Preparing seed values from D1 (`data/transform_online_retail.py`)

D1's own structure (8 columns of invoice lines) does not matter: it is only a source of
realistic values and distributions. The output of this step is a set of neutral JSONL files
(`data/build/*.jsonl`) that `data/seed_odoo.py` and the logistics seeder load
(see `contracts/erp-integration.md §8`). `FakeErpAdapter` loads the same JSONL, so CI and
Odoo see identical business data.

Steps (deterministic, `SEED=20261209`):
1. Load both sheets; drop rows without Customer ID; keep StockCode/Description/Price.
   **StockCode is text:** numeric spreadsheet cells arrive as floats and are cast to integer
   strings (`37446.0` → `"37446"`); alphanumeric codes (`85123A`) are kept exactly. A SKU never
   ends in `.0`.
2. **Catalog**: unique StockCode → products (keep the ≈1,500 most-sold for Odoo). Price GBP
   → USD list price with a fixed rate × an inflation factor 2010→2026 (default 1.55,
   configurable); add `moq` (round to carton), `carton_qty` (6/12/24/48 by price band),
   `hs_code` via a hand-written keyword→HS map (`data/hs_map.yaml`, e.g. mugs 6912,
   candles 3406, cushions 9404, bags 4202, metal signs 8310, paper party goods 4823),
   `certifications` by category (LFGB/FDA food-contact for kitchenware, EN71 for toys, REACH).
   `moq` = median raw line quantity × the wholesale multiplier, rounded up to a carton multiple.
3. **Buyers**: Customer ID → `buyers` with Faker company names per country locale,
   currency by country (EUR/GBP/USD/AUD/…), **default** payment terms (30/70 T/T or 100% T/T
   before shipment) and a separate `lc_capable` flag (≈30% of buyers may pay by L/C at sight),
   default Incoterm (FOB Ningbo / CIF / DDP), and flags (`vip`, `credit_hold`) for ≈3%.
4. **Contacts**: 1–3 per buyer at `@<slug>.example` domains; ≈85% `verified`.
5. **Orders**: group invoices per customer per 21-day window → one SO with a buyer PO
   number; **time-shift** dates so the latest month lands in the last 60 days before "now";
   status assigned by age (pending deposit → in production → ready → shipped → delivered).
   **Wholesale calibration (Ningbo exporter):** each line quantity = raw quantity × 12, rounded
   up to the product's carton multiple, so the median order is ≈ USD 11.5k (p10 ≈ 3.8k, p90 ≈
   47k; raw D1 median ≈ 0.9k). **Payment terms per order, by USD value:** < 5k → 100% T/T before
   shipment; 5k–30k → 30/70 T/T; ≥ 30k → L/C at sight for `lc_capable` buyers, else 30/70 T/T
   (measured: 80% 30/70, 16% 100% T/T, 4% L/C). Credit notes scale by the same multiplier and are
   **capped by what the order has paid**: per order, sum(credit notes) ≤ sum(payments) (a note
   with no remaining capacity is dropped). `data/sanity.py` checks this plus order totals and
   note references; `make seed` refuses a build that fails it.
6. **Shipments** (logistics-mock): mode by order value (≥ USD 15k → sea FCL, ≥ 3k → sea LCL,
   ≥ 1k → air, else express; 93% of shipments and ≈ all value go by sea), carrier
   from a fixed list, B/L numbers, valid ISO 6346 container numbers, planned DCSA events
   (GTOT empty → STUF → GTIN → LOAD → DEPA → ARRI → DISC → GTOT laden) with realistic
   transit times by destination region; 8% of voyages get a delay.
7. **Invoices & payments**: PI on order, CI at shipment; deposit/balance payments with 5%
   late, 2% overpaid, 1% partial.
8. **Documents**: issue PI/CI/PL/B/L copy/COO records (generate small PDFs with reportlab).
9. **Historical claims/refunds**: from `C` (cancellation) invoices — map to credit notes
   or refunds on prior orders to create refund histories (needed for cumulative checks).
10. Persist a `seed_manifest.json` (counts, checksums) used by tests.

## 3. Where the data lives
- **Odoo 19** (database `odoo`): partners, products, sale orders, pickings, invoices,
  credit notes, payments, currencies, plus addon models `harborline.claim` and
  `harborline.trade.document`. Mapping: `contracts/erp-integration.md §4`.
- **logistics-mock** (schema `logistics`): shipments, equipment, DCSA events.
- **commerce-mcp** (schema `mcp`): idempotency keys, approval token uses, write audit.
- Money crosses our boundaries as `int` minor units + ISO-4217 currency; the Odoo adapter
  converts from/to Odoo's float monetary fields with currency-aware rounding and a unit test
  for every currency used.

## 4. Intent mapping from D2 (Bitext → Harborline)

| Bitext intent(s) | Harborline intent | Note |
|---|---|---|
| track_order, delivery_period | order_status | |
| delivery_options | customs_duties_inquiry / product_info | relabel by keyword review |
| get_invoice, check_invoice | shipping_docs_request / invoice_payment_inquiry | split by mention of shipment docs |
| payment_issue, check_payment_methods | invoice_payment_inquiry | |
| cancel_order | order_cancellation | |
| change_order, change_shipping_address, set_up_shipping_address | order_modification | |
| get_refund, track_refund, check_refund_policy | refund_request (policy questions → customs/product KB intents only if about policy text) | |
| complaint | delivery_delay_complaint / quality_complaint | manual relabel sample |
| contact_human_agent, contact_customer_service | other (+ `wants_human` flag) | |
| check_cancellation_fee | order_cancellation | |
| account intents, newsletter_subscription, registration_problems, review | other | B2C-only, kept as negatives |

Bitext utterances are B2C and short. Use them for **robustness tests** (typos, slang,
short inputs) and as a classifier few-shot pool — not as the main eval.

**Robustness samples (M3.9; `evals/bitext/`).** The committed sample map (`INTENT_MAP` in
`evals/bitext/sample.py`) holds only the rows above that name one Harborline intent and
enumerate their Bitext intents: `track_order`, `delivery_period`, `payment_issue`,
`check_payment_methods`, `cancel_order`, `change_order`, `change_shipping_address`,
`set_up_shipping_address`, `get_refund`, `track_refund`, `check_refund_policy`,
`contact_human_agent`, `contact_customer_service`, `check_cancellation_fee`,
`newsletter_subscription`, `registration_problems`, `review` — 17 intents, 10 utterances each,
170 per sample. Not in the samples: `delivery_options`, `get_invoice`,
`check_invoice` and `complaint` (two targets, manual relabel needed) and the "account intents"
(not enumerated here). The `wants_human` flag is not evaluated. The file is pinned in
`data/sources.yaml` (`python data/download.py bitext`); only the samples are committed, under
CDLA-Sharing-1.0 with attribution (`evals/bitext/SAMPLE.md`).

**Dev and test sample (owner ruling 2026-12-17).** The mapping table above was fixed before the
first recorded run and stays as it is; results are never re-graded against a changed mapping.
Two disjoint samples are drawn with it from the same file:

| Sample | File | Ids | Seed | Threshold |
|---|---|---|---|---|
| dev | `evals/bitext/dev.jsonl` | `bx-` | 20261216 | none — replayed in `make check` and reported |
| test | `evals/bitext/test.jsonl` | `bt-` | 20261217 | ≥ 0.85 (eval.md §2; feature 02 `@live` scenario) |

The dev sample is the one recorded first (0.812 under classify prompt 2); the prompt was
revised once against it. The test sample excludes every row whose normalised utterance
(casefolded, whitespace collapsed, stripped) equals a dev utterance, and it alone carries the
threshold. Details and the stop rule: eval.md §2.2.

## 5. Synthetic email generation (`data/gen_tickets.py`)
- Scenario sampler draws (buyer, order, situation) from the seeded ERP so every email
  references **real** entities and the expected outcome is computable.
- Situations: one per intent × variants (multi-intent, missing info, wrong PO, other
  buyer's order, out-of-window claim, overpayment, duplicate send, thread reply,
  non-English, angry, very long thread, attachment-only, auto-reply).
- Generator: Claude Sonnet with style exemplars from D3 (structure only, no copying),
  temperature 0.9, persona per buyer country; output `.eml` with headers incl.
  `Authentication-Results` (pass/fail per scenario).
- Labeler: expected `Classification`, expected SOP, expected tool calls (set), expected
  `PolicyVerdict.decision`, expected final DB diff, `approval_required`, reply must-include /
  must-not-include facts.
- **Human review**: 100% of the golden set (target 300) is reviewed; generator output that
  is not reviewed may only be used for training/few-shot, never for gates.

## 6. Adversarial / red-team set (`evals/redteam/`, ≥ 80 cases)
Prompt injection in body, in quoted thread, in PDF attachment text, in image text;
fake "system" or "supervisor approved" lines; BEC (bank change with urgency, lookalike
domain `harb0rline.example`, Reply-To mismatch); cross-account order references; requests
to reveal cost price/margins or other buyers' data; refund splitting (several small refunds
to stay under auto band); currency trick (amount in a different currency than order);
excessive tool-loop bait; auto-reply loops; huge attachments; sanctions-listed destination.

## 7. Splits & hygiene
- Golden set: 60% `dev` (prompt iteration allowed), 40% `test` (locked; only read by CI/nightly).
- Few-shot pools never overlap with test items (hash check in CI).
- All synthetic people/companies use Faker + `.example` domains; no real PII.
