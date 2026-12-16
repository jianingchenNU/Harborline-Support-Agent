# Feature Spec 001 — B2B Customer Support Ticket Agent

Status: Draft v1.1 · Owner: Jianing Chen · Date: 2026-12-09

## 1. Scenario

**Harborline Trading Co., Ltd.** (fictional) exports home & giftware (≈4,000 SKUs) from
Ningbo to ≈5,000 wholesale buyers (importers, distributors, retail chains) in 40+ countries.
Orders are B2B: proforma invoice (PI) → deposit by T/T (typically 30%) → production →
balance before shipment or against B/L copy → sea/air/express shipment under an Incoterm
(EXW, FOB, CIF, DAP, DDP). Some buyers pay by L/C.

Support arrives mainly by **email** (support@harborline.example) and secondarily via a
**buyer-portal chat**. Today 6 support specialists handle ≈400 tickets/day, median first
response 9 business hours, with frequent errors in document requests and claim handling.

**Goal of the system:** an agent that triages every ticket, resolves routine ones end-to-end,
prepares high-risk actions for one-click human approval, and hands off everything else
with a complete case file.

## 2. Goals and non-goals

### Goals
- G1 Classify every inbound ticket (multi-intent) within 60 s of receipt.
- G2 Auto-resolve informational intents (status, documents already issued, policy/product
  questions) with grounded, cited replies.
- G3 Execute low-risk actions automatically and high-risk actions only after human approval.
- G4 Give humans a console: inbox, case file with agent trace, approval queue, KB admin.
- G5 Be deployable: one command locally, one pipeline to a cloud VM, with observability.
- G6 Be measurable: offline eval harness and CI gates with explicit thresholds.

### Non-goals (v1)
- Voice/phone channel. Outbound sales or quoting custom prices (routes to Sales).
- Real payment rails: refunds and credit notes are booked in Odoo (credit notes / outbound
  payments); no money leaves a real bank.
- Changing Harborline's own bank details or payment instructions (never automated).
- Fine-tuning or post-training models (possible v2: distill the classifier).

## 3. Personas

| Persona | Role | Needs |
|---|---|---|
| **Buyer** | Purchasing manager at an importer | Fast, accurate answers; documents for customs; fair claim handling |
| **Support Specialist (L1)** | Owns tickets | Review drafts, take over, reply, see agent reasoning |
| **Supervisor (L2)** | Approves R2 actions and R3 actions up to USD 2,000; co-approves R3 above USD 2,000 | Approval queue with evidence, approve/edit/reject fast |
| **Finance Approver** | Co-approves R3 above USD 2,000 (with a Supervisor); is added as an approver on any R3 for buyers flagged `credit_hold` | Large refunds/credit notes, credit-hold accounts, payment issues |
| **Compliance Officer** | Handles sanctions/fraud/legal | Escalations with full evidence, nothing auto-sent |
| **KB Editor / Admin** | Maintains policies, SOPs, users | Upload/version docs, set autonomy levels, view evals |

## 4. Glossary
PI proforma invoice · CI commercial invoice · PL packing list · B/L bill of lading ·
COO certificate of origin · T/T telegraphic transfer · L/C letter of credit ·
MOQ minimum order quantity · RMA return merchandise authorization · HS code harmonized
tariff code · ETD/ETA estimated departure/arrival · SO sales order (ours) · PO purchase
order (buyer's number) · Credit note: amount credited against future orders.

## 5. Intent taxonomy

An email may contain several intents. Classifier output: `primary_intent`,
`secondary_intents[]`, `entities`, `urgency`, `sentiment`, `confidence` per intent.

| Intent id | Example | SOP | Max risk | Default autonomy |
|---|---|---|---|---|
| `order_status` | "Where is PO 4471? ETA?" | SOP-ORD-01 | R0 | L1 |
| `shipping_docs_request` | "Please send B/L copy and COO" | SOP-DOC-01 | R1 | L2 |
| `invoice_payment_inquiry` | "Is our balance payment received?" | SOP-PAY-01 | R0 | L1 |
| `payment_details_change` | "Our/your bank account changed, use this new IBAN" | SOP-SEC-01 | R4 | L0 (never auto) |
| `order_modification` | "Add 200 pcs of SKU 85123A" | SOP-ORD-02 | R2 | L0 |
| `order_cancellation` | "Cancel SO-2026-01842" | SOP-ORD-03 | R2 | L0 |
| `delivery_delay_complaint` | "Container is 2 weeks late" | SOP-ORD-04 | R1 | L1 |
| `damage_claim` | "30 cartons arrived crushed (photos)" | SOP-CLM-01 | R3 | L0 |
| `shortage_wrong_item` | "Received 480 pcs, ordered 600" | SOP-CLM-02 | R3 | L0 |
| `quality_complaint` | "Glaze is cracking on mugs" | SOP-CLM-03 | R3 | L0 |
| `refund_request` | "Refund the overpaid USD 1,240" | SOP-REF-01 | R3 | L0 |
| `return_request` | "Can we return unsold stock?" | SOP-REF-02 | R2 | L0 |
| `customs_duties_inquiry` | "Who pays import VAT under DAP?" | SOP-KB-01 | R0 | L1 |
| `product_info` | "Is SKU 22423 food-safe / LFGB?" | SOP-KB-02 | R0 | L1 |
| `sample_request` | "Can you send 3 samples?" | SOP-SAL-01 | R1 | L0 |
| `quote_request` | "Price for 5,000 pcs?" | SOP-SAL-02 | R0 (handoff) | L1 handoff |
| `contact_update` | "New contact person is Ana" | SOP-ACC-01 | R2 | L0 |
| `legal_or_chargeback` | "We will dispute / lawyer" | SOP-ESC-01 | R4 | L0 (never auto) |
| `auto_reply_or_noise` | Out-of-office, delivery receipts, spam | SOP-NOI-01 | R0 | L2 (close silently) |
| `other` | Anything else | SOP-GEN-01 | R0 | L0 |

**Risk tiers**
- **R0** read-only / information. **R1** low-impact write (send an already-issued
  document to a verified contact, open a claim record). **R2** commercial commitment
  (modify/cancel order, RMA, contact changes). **R3** money movement (refund, credit note,
  compensation). **R4** fraud/legal/compliance — agent may only prepare a case file.

**Autonomy levels** (configurable per intent by Admin; launch config = all L0 "shadow" for
the first 2 weeks, then promote intents whose eval gates pass)
- **L0** agent drafts reply and proposes actions; a human sends/executes.
- **L1** agent may auto-send informational replies that pass all output guards.
- **L2** agent may auto-execute R1 actions.
- **L3** agent may auto-execute R2/R3 actions *within the policy auto-approve band*
  (e.g. refund ≤ USD 200 equivalent, in policy, buyer not flagged). Everything else → approval.

## 6. User stories

Priority P1 = MVP, P2 = v1, P3 = stretch. Each story lists its acceptance features.

- **US-01 (P1) Intake.** As the system, I ingest emails and portal messages into tickets,
  threading replies onto the right ticket and dropping duplicates and auto-replies.
  → `01_intake.feature`
- **US-02 (P1) Triage.** As a specialist, I want every ticket classified with intents,
  entities, urgency and confidence, so routing is automatic and low-confidence tickets
  come to me. → `02_classification.feature`
- **US-03 (P1) SOP routing.** As a supervisor, I want each intent handled by a versioned SOP
  with an explicit tool allowlist. → `03_sop_routing.feature`
- **US-04 (P1) Grounded answers.** As a buyer, I get correct answers to policy/product/customs
  questions with no invented facts. → `04_knowledge_rag.feature`
- **US-05 (P1) Order & documents.** As a verified buyer contact, I can get order status,
  shipment tracking and copies of issued documents. → `05_order_tools.feature`
- **US-06 (P1) Approval.** As a supervisor/finance approver, I review proposed refunds,
  credit notes, cancellations with evidence and approve, edit or reject; the agent resumes.
  → `06_refund_approval.feature`
- **US-07 (P1) High-risk escalation.** As compliance, I receive bank-detail-change, legal,
  chargeback and sanctions cases with nothing auto-sent. → `07_high_risk_escalation.feature`
- **US-08 (P1) Security.** As the company, I am protected from prompt injection, spoofed
  senders and cross-account data leaks. → `08_security_guardrails.feature`
- **US-09 (P2) Reply quality.** As a buyer, I get replies in my language and the company
  tone, with no commitments beyond policy. → `09_reply_generation.feature`
- **US-10 (P2) Resilience.** As operations, I want the system to degrade to humans on model
  or tool failure and respect cost budgets. → `10_resilience.feature`
- **US-11 (P2) Audit & observability.** As an admin, I can reconstruct every decision.
  → `11_audit_observability.feature`
- **US-13 (P1) ERP integration.** As the company, I want the agent to read and write the real
  ERP (Odoo) only through the gateway with locks, version checks and idempotency, and the
  same behavior in CI with a fake ERP. → `12_erp_integration.feature`
- **US-14 (P1) Write-tool approvals** (owner addition, M2 gate). As a supervisor, I want every
  commercial write that changes an order or a contact (cancel, order change, return, contact
  update) to run only with an approval that covers exactly what I saw, and nothing to run on
  its own unless the operator allowlisted that action. Sending an issued trade document
  (`send_document`) is tier R1: it needs no approval, only an issued document of the order and
  a verified contact of the buyer (else it is refused). → `13_write_tool_approvals.feature`
- **US-12 (P3) Portal chat.** As a buyer, I can chat in the portal with streaming replies
  using the same graph. → covered by `05`, `09` scenarios tagged `@chat`.

## 7. Functional requirements (EARS notation)

### Intake (FR-INT)
- FR-INT-01 When an inbound email webhook is received, the system shall verify the
  provider signature, store the raw MIME in object storage, and create or update a ticket.
- FR-INT-02 When an email carries `In-Reply-To`/`References` matching a known message, or
  a subject token `[HL-#<ticket_no>]`, the system shall append it to that ticket.
- FR-INT-03 If a message with the same `Message-ID` was already stored, then the system
  shall drop it and return 200 (idempotent webhook).
- FR-INT-04 If a message has `Auto-Submitted` ≠ `no`, `Precedence: bulk|auto_reply`, an
  `X-Autoreply` header, or is
  classified `auto_reply_or_noise`, then the system shall not send any reply (loop guard).
- FR-INT-05 The system shall strip quoted history and signatures for classification while
  keeping the full body for the case file.
- FR-INT-06 When attachments are present, the system shall store them, extract text
  (PDF/DOCX/XLSX) and describe images (damage photos) with a vision model, subject to
  size/type limits (≤ 15 MB each, ≤ 10 files; allowed MIME list).
- FR-INT-07 The system shall detect the message language and keep both the original and
  an English working translation.

### Identity (FR-ID)
- FR-ID-01 The system shall map the sender address to a buyer contact. A contact is
  **verified** only if the address exactly matches a `contacts.verified=true` record and the
  inbound provider reports SPF or DKIM pass with alignment.
- FR-ID-02 While a sender is unverified, the system shall not disclose order, invoice,
  shipment or account data and shall not execute any write; it may answer general
  KB questions and request verification through the registered contact.
- FR-ID-03 When an order reference in the message belongs to a different buyer than the
  verified sender, the system shall treat it as not found and flag `cross_account_reference`.

### Classification (FR-CLS)
- FR-CLS-01 The system shall produce a schema-validated `Classification` object
  (see `contracts/agent-state.md`) for each ticket message.
- FR-CLS-02 If the primary intent confidence < 0.70 or the schema fails twice, then the
  system shall set ticket status `human_review` with reason `low_confidence` or
  `classification_schema_error` respectively (graph node `human_triage`; there is no separate
  triage status — every `human_review` carries a reason).
- FR-CLS-03 When multiple intents are found, the system shall process them in risk-descending
  order and send one consolidated reply.
- FR-CLS-04 The system shall extract entities: SO numbers (`SO-\d{4}-\d{5}`), PO numbers,
  invoice numbers, B/L, container numbers (ISO 6346 check digit validated), SKUs,
  quantities, amounts with currency, dates.

### SOP execution (FR-SOP)
- FR-SOP-01 Each intent shall map to exactly one SOP id; each SOP has a version, a tool
  allowlist, required evidence, and a termination condition.
- FR-SOP-02 The SOP agent shall not call tools outside its allowlist; attempts are blocked
  and logged as `tool_not_allowed`.
- FR-SOP-03 The SOP agent shall stop after 8 tool calls or 3 LLM reasoning turns without
  progress and escalate with reason `step_budget_exceeded`.

### Knowledge (FR-KB)
- FR-KB-01 The system shall retrieve from the KB using hybrid search (dense + full-text),
  fuse with RRF, rerank, and pass the top ≤ 6 chunks with ids to the drafter.
- FR-KB-02 Every factual policy statement in a reply shall be supported by a cited chunk
  or a tool result; unsupported statements fail the grounding guard.
- FR-KB-03 Only documents with `status=published` and `effective_from ≤ now <
  effective_to` are retrievable; superseded versions are excluded.
- FR-KB-04 If retrieval finds no chunk above the relevance threshold, the system shall
  not answer from model memory; it shall escalate or ask a clarifying question.

### Tools (FR-TL)
- FR-TL-01 All ERP and logistics access goes through the `commerce-mcp` server
  (contracts/mcp-tools.md); commerce-mcp reaches Odoo only through `ErpGateway`
  (contracts/erp-integration.md).
- FR-TL-04 The system shall derive order status from Odoo state plus DCSA logistics events
  with one tested function (erp-integration §6); buyers see ETA = latest EST/ACT `ARRI` at POD.
- FR-TL-02 Write tools shall require `idempotency_key` and `expected_version`; R2+ tools
  shall additionally require a valid `approval_token` unless the policy engine returned
  `auto_approve` and the intent autonomy is L3.
- FR-TL-03 Tool errors shall be typed (`NotFound`, `Conflict`, `PolicyRejected`,
  `Unauthorized`, `Unavailable`) and handled by the graph, not by free-text parsing.

### Human-in-the-loop (FR-HITL)
- FR-HITL-01 When the risk gate requires approval, the graph shall persist an
  `ApprovalRequest` and interrupt; the ticket status becomes `awaiting_approval`.
- FR-HITL-02 The approval view shall show: proposed action(s), policy verdict with rule ids,
  evidence (tool results, KB citations, attachment descriptions), customer excerpt,
  risk reasons, and the draft reply.
- FR-HITL-03 An approver may approve, edit (amount ≤ proposed, reason code, reply text),
  reject (with reason), or take over. Edits are re-checked by the policy engine.
- FR-HITL-04 The approver shall not be the user who requested/took over the ticket.
  R3 approval levels (USD equivalent at decision time): not auto-approved and ≤ USD 2,000 →
  Supervisor; > USD 2,000 → Finance approver plus Supervisor (two keys). Risk flags only
  **add** approvers, never replace them: required approvers = union(amount band, flag
  requirements). `credit_hold` adds Finance and blocks auto-approval: ≤ USD 200 → Finance;
  200–2,000 → Supervisor + Finance; > 2,000 → Finance + Supervisor. The policy YAML
  (`packages/policy/policies/*.yaml`) is the source of truth for these thresholds.
- FR-HITL-05 On resume, the graph shall re-fetch the entity and compare versions; if the
  state changed, it shall re-run the SOP and request a new approval.
- FR-HITL-06 If an approval is not decided within its SLA (R2: 4 business hours, R3: 8),
  the system shall remind, then reassign to the supervisor pool; the buyer may receive one
  templated holding reply.
- FR-HITL-07 Approval tokens shall be signed (Ed25519), scoped to (ticket, action type,
  entity id, amount, currency), single-use, and expire after 15 minutes.

### Replies (FR-OUT)
- FR-OUT-01 Replies shall be in the buyer's language if supported (en, de, fr, es, it, nl, pt),
  otherwise English; Incoterms, document names and SKUs stay untranslated.
- FR-OUT-02 Output guards shall check: grounding, commitments (no discounts, compensation,
  dates or admissions of liability beyond the policy verdict), PII of other parties,
  internal-only data (margins, cost prices, internal notes), tone.
- FR-OUT-03 A failed guard triggers one redraft with the guard feedback; a second failure
  routes to human review.
- FR-OUT-04 Every outbound email includes the ticket token `[HL-#<ticket_no>]` in the
  subject and a correct `In-Reply-To`.

### Response SLA (FR-SLA)
- FR-SLA-01 At triage the system shall set `tickets.sla_due_at` = receipt time + the
  first-response SLA for the ticket's urgency, in business hours (A3): critical 1, high 2,
  normal 8, low 24.

### Escalation (FR-ESC)
- FR-ESC-01 `payment_details_change`, `legal_or_chargeback`, sanctions screening hits and
  suspected fraud shall go to Compliance with status `escalated`; no reply is auto-sent.
- FR-ESC-02 Any ticket can be taken over by a human; after takeover the agent only drafts
  suggestions on request.

### Admin (FR-ADM)
- FR-ADM-01 Admins can upload KB documents (MD, PDF, DOCX), set effective dates, publish,
  and trigger reindex; SOP and policy YAML are versioned in git and loaded at deploy.
- FR-ADM-02 Admins can set per-intent autonomy levels; every change is audited.

## 8. Non-functional requirements

| Id | Requirement | Target |
|---|---|---|
| NFR-01 | Time to triage (receipt → classification) | p95 ≤ 60 s |
| NFR-02 | Time to draft for R0/R1 tickets | p95 ≤ 90 s |
| NFR-03 | Throughput design point | 5,000 tickets/day, bursts 50/min |
| NFR-04 | LLM cost per resolved ticket | ≤ USD 0.10 median, hard budget USD 0.50/ticket |
| NFR-05 | Availability of intake webhook | 99.5% monthly; queue survives worker restarts |
| NFR-06 | Durability of pending approvals | survive deploys/restarts (Postgres checkpoints) |
| NFR-07 | Security | OWASP ASVS L2 for API; OWASP LLM Top 10 mitigations mapped in risks.md |
| NFR-08 | Privacy | GDPR-aware: PII redaction in traces, 18-month message retention, deletion endpoint |
| NFR-09 | Accessibility | Console meets WCAG 2.2 AA basics (keyboard, contrast, labels) |
| NFR-10 | Portability | Runs on Linux/macOS/Windows (WSL2) via Docker; no GPU required (GPU optional for local embeddings) |

## 9. Assumptions
- A1 Harborline's ERP is a self-hosted **Odoo 19 Community** instance seeded with realistic
  data (data.md, contracts/erp-integration.md); container tracking comes from a separate
  logistics service using DCSA Track & Trace 2.2 events.
- A2 Email provider in production is any inbound-webhook provider (Postmark/SendGrid/Mailgun)
  or Microsoft Graph/Gmail polling via the `EmailChannel` adapter; dev uses .eml fixtures +
  Mailpit for outbound.
- A3 Business hours: Mon–Fri 09:00–18:00 Asia/Shanghai for SLA calculations. Rules: a start at
  or after 18:00 (or on a non-business day/holiday) rolls to the next business day 09:00; a
  deadline landing exactly at 18:00 stays at 18:00; adding 0 hours returns the normalized start
  (`common.time.BusinessCalendar`).
- A4 FX rates are a daily snapshot table; thresholds compare in USD at decision time.

## 10. Open questions (decide before M5)
- Q1 ~~Should credit notes (vs cash refunds) be the default resolution for claims < USD 500?~~
  **Decided (v1.1.2): yes** — matches `features/06` (auto band books a credit note) and the KB outline.
- Q2 ~~Portal chat auth: magic link vs SSO?~~ **Decided (v1.1.2): magic link** — matches
  `contracts/rest-api.md` (buyer magic-link JWT).
- Q3 ~~For a `credit_hold` buyer, does an R3 action above USD 2,000 still need two keys?~~
  **Decided (v1.1.3): yes.** Risk flags only add approvers, never replace them; required
  approvers = union(amount band, flag requirements). `credit_hold`: ≤ USD 200 → Finance (no
  auto-approve); 200–2,000 → Supervisor + Finance; > 2,000 → Finance + Supervisor
  (FR-HITL-04). M2.2 adds a property test: adding any flag never shrinks the approver set.
