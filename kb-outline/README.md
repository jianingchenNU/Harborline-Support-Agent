# Knowledge base outline (to author in M4.1)

Draft each document with an LLM from this outline, then **review it yourself**; the KB is
the company's voice and the RAG eval depends on it. Each doc has front-matter:

```yaml
---
doc_id: claims-returns-policy
title: Claims & Returns Policy
version: v5
status: published        # draft | published | superseded
effective_from: 2026-10-01
effective_to: null
lang: en
tags: [claims, refunds, returns]
---
```

| doc_id | Title | Must contain (testable facts) |
|---|---|---|
| claims-returns-policy | Claims & Returns Policy (v5; also author a superseded v4 with a 10-day damage window) | Damage claims ≤ 7 days after delivery with photos of cartons + items + shipping marks; shortage/wrong item ≤ 14 days; quality ≤ 30 days with defect samples; credit note default < USD 500; returns of unsold stock not accepted |
| refund-policy | Refunds & Credit Notes | Refund to original payment method; bank fees borne by party at fault; overpayments refunded or held as credit at buyer's choice; processing 5–10 business days after approval |
| payment-terms | Payment Terms & Methods | 30% T/T deposit / 70% before shipment; L/C at sight for approved buyers; **Harborline never changes bank details by email — verification by phone call to known number** |
| incoterms-guide | Incoterms & Duties Guide | EXW, FOB Ningbo, CIF, DAP, DDP responsibilities; who pays freight, insurance, export/import clearance, duties and VAT; risk transfer points (uses Incoterms® 2020 rules, paraphrased) |
| shipping-guide | Shipping, Lead Times & Tracking | Production lead times by category; sea transit times by region; how to read B/L and container numbers; delay notification policy |
| documents-guide | Export Documents | PI, CI, PL, B/L copy/telex release, COO (issued after vessel departure, 3–5 business days), test reports on request |
| order-changes | Order Changes & Cancellations | Free changes before production; changes during production subject to feasibility + fee; cancellation fee 15% of affected lines in production; no cancellation after shipment |
| samples-policy | Samples | Up to 3 SKUs free for qualified buyers, courier cost paid by buyer unless order follows |
| product-compliance | Product Compliance & Certifications | Food-contact (LFGB, FDA), toy safety (EN 71), REACH; where certificates are available |
| care-instructions | Product Care & Use | Where to find dishwasher/microwave guidance: product care facts come from product data (the specification of the product), not the KB; only general, verified statements (owner decision 2026-12-17, changelog v1.1.8; before: "Dishwasher/microwave guidance per material family") |
| customs-faq | Customs FAQ | HS code disclaimer (buyer's broker decides final classification), common EU/UK/US questions |
| escalation-contacts | How to Reach a Human | Reply HUMAN; business hours (Asia/Shanghai); no phone numbers for bank changes in email |
| faq-general | General FAQ | MOQ, mixed containers, labeling/private label routing to Sales |

Also author `kb/glossary.yaml` (terms never translated: Incoterm names, PI, CI, PL, B/L,
COO, HS, SKU, SO, PO, T/T, L/C).
