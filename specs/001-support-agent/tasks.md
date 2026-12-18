# Tasks — phased, gated

Rules: one phase at a time; a phase is done only when its **Gate** is met. Stop and report
after each phase. `[P]` = can be done in parallel with other `[P]` tasks in the same phase.

## M0 — Skeleton & tooling
- [x] M0.1 uv workspace with `apps/*`, `services/*`, `packages/*`; ruff, pyright, pytest, pytest-bdd, hypothesis configured
- [x] M0.2 `infra/compose.dev.yml`: postgres 17 (+pgvector), valkey, minio, mailpit, TEI (embed + rerank), langfuse stack; `make up/down/logs`
- [x] M0.3 `packages/common`: settings, async DB session, Money type, UTC/business-time utils, error types, structlog, OTel bootstrap
- [x] M0.4 FastAPI app with `/healthz`, `/readyz`, `/metrics`; arq worker stub
- [x] M0.5 pytest-bdd wiring: `tests/bdd/conftest.py`, `FakeChatModel` + fixture recorder, tag handling (`@live` skipped by default)
- [x] M0.6 GitHub Actions `ci.yml` (lint, typecheck, tests, build)
- [x] M0.7 M0 follow-ups: FakeChatModel/RecordingChatModel tool calls + structured output (sync/async); readiness logging, engine disposal, Money non-finite guard, Valkey DB split + password via config file, OTel redaction hook, business-time rules; spec decisions v1.1.2
- **Gate:** `make up && make check` green on a clean clone; all feature files collected (scenarios pending).

## M1 — Data, Odoo & logistics
- [x] M1.1 `data/licenses/check.py` + REPORT.md
- [x] M1.2 `data/transform_online_retail.py` → `data/build/*.jsonl` per data.md §2 (deterministic, time-shift, inflation)
- [x] M1.3 Odoo 19 container in compose (pinned digest), modules installed, integration user + API key, `scripts/odoo_introspect.py` → `contracts/odoo-fields.snapshot.json`
- [x] M1.4 `harborline_trade` addon (fields + claim + trade document models) with Odoo unit tests
- [x] M1.5 `packages/erp_gateway`: Protocol, `FakeErpAdapter` (loads JSONL), `OdooAdapter` (JSON-2), money conversion, order-status derivation (erp-integration §6)
- [x] M1.6 Contract test suite for both adapters (`@odoo` marker for the real one)
- [x] M1.7 [P] `services/logistics-mock`: DCSA T&T 2.2 events, simulator clock, API
- [x] M1.8 [P] `data/seed_odoo.py` + logistics seeder + document PDFs; `seed_manifest.json`; Odoo snapshot dump + `make reset-odoo`
- **Gate:** `make seed` reproducible (same manifest twice); contract suite green on Fake (CI) and on Odoo (`make test-odoo`); the gateway-level `12_erp_integration` scenarios pass (PO via customer reference, status derivation outline, ETA, money conversion — `@deterministic` on Fake in CI, `@odoo` ones also on Odoo) plus the two `@odoo`-only scenarios in `make test-odoo`. The other `@deterministic` scenarios of `12` need commerce-mcp/graph and are bound in M2.3 (credit note booked, concurrency, version mismatch, idempotent retry) and M5.2 (ERP unavailable → `human_review`/`erp_unavailable`) — changelog v1.1.3.

## M2 — MCP server & policy engine
- [x] M2.1 `services/commerce-mcp` with read tools (contracts/mcp-tools.md) over `ErpGateway` + logistics, buyer scoping, typed errors
- [x] M2.2 `packages/policy`: YAML loader, typed rule interpreter, `PolicyVerdict`; refunds/claims/cancellation/order-change policies; approvers = union(amount band, flag modifiers) (spec Q3); Hypothesis property: adding any flag never shrinks the required-approver set
- [x] M2.3 Write tools + approval-token verification (Ed25519), jti single-use, idempotency, per-order advisory lock + version-token check; binds `12_erp_integration` credit-note-booked, concurrency, version-mismatch and idempotent-retry scenarios
- [x] M2.4 Assert tool list excludes forbidden capabilities
- [x] M2.0 M1 follow-ups: Odoo idempotency ledger (`harborline.idempotency.log`, one helper call per write), logistics migration retry on connection errors only, `x_lc_capable` default bypass closed, seed one-line errors + dump-guard docs, reset upgrades the addon, pre-commit hook (`make hooks`)
- **Gate:** `12_erp_integration` lock/version/idempotency scenarios + `06` "tool rejects without token", "token replay", "token scope mismatch", "idempotent retry" pass; `13_write_tool_approvals` deterministic scenarios pass (owner addition, bound in M2); read tools proven through MCP at contract level (`05_order_tools` scenarios need the graph and drafting and are bound in M5/M6 — changelog v1.1.4); `06` "Small in-policy claim is auto-approved within the L3 band" is bound in M3/M6 (owner decision: photo evidence from ticket attachments in M3, reply step in M6); SOP tool allowlists (gate finding G8) are deferred to M5.2; gate finding G6 (approval-path scenarios of `cancel_order`, `request_order_change`, `create_rma`, `update_contact`, `send_document`) is covered by the owner's `13_write_tool_approvals`, bound in M2; gate round 2 (R1–R11, changelog v1.1.4) fixes pass, R8 is open as M3.6; policy property tests pass.

## M3 — Intake & classification
- [ ] M3.0 CI pulls Docker Hub images anonymously and can be throttled on shared runners; authenticate the pulls or use a registry mirror, digests re-verified by the researcher. (Open: the repository has no `DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN` secrets, checked 2026-12-16.)
- [x] M3.1 Email webhook (signature verify), raw MIME to MinIO, Message-ID dedupe, threading; a redelivery of a stored but unprocessed message enqueues its job again (deterministic job id); the API refuses to start without an `EMAIL_WEBHOOK_SECRET` of at least 32 bytes
- [x] M3.2 Normalizer: quote/signature stripping, HTML→text, attachments extraction, language ID
- [x] M3.3 Sender verification (contacts + Authentication-Results parsing), per message: the result is stored on the message row; `tickets.buyer_id` is set once by the first verified message and never changed; a verified contact of another buyer on the thread → flag `cross_account_reference`, `human_review`/`cross_buyer_sender`
- [x] M3.4 `classify` node (Haiku, structured output, repair retry), entity validators; static intent → SOP-id map (data); `plan_subtasks` ordering as a pure function; the `<untrusted_email>` delimiter is neutralised in untrusted text before the model call
- [x] M3.5 Ticket status machine + `ticket_events` audit (append-only trigger)
- [x] M3.6 Prove that `_meta.sender_verified` and `_meta.acting_buyer_id` on commerce-mcp write calls are set by deterministic worker code from the email authentication (M3.3), never by the LLM tool-call path (M2 gate round 2, R8) — test first: a tool call proposed by the model cannot set or override either key
- [x] M3.7 LLM record/replay cassettes (keyed by model + request hash, no credentials on disk, miss = test failure), committed cost ledger with researcher-verified price table (reservation before, usage after each call; caps per run / phase / project; unknown model or > 20,000 input tokens refused), `make test-live` (the only live target) and `make eval` (offline replay)
- [x] M3.8 Photo evidence: view `app.ticket_photo_evidence` (contract in mcp-tools.md) granted to `mcp_app`; commerce-mcp counts distinct sha256 of damage photos on messages verified for the ticket's buyer, only when that buyer is the acting buyer; fail closed to 0
- [x] M3.9 Classifier eval set (30 designed cases + 3 vision + 3 translation) and the two fixed, disjoint Bitext samples (dev and test, 170 utterances each: 10 for each of the 17 single-target intents, one recorded seed per sample; licence verified first; the 0.85 threshold applies to the test sample only, the dev sample is reported), each recorded once through the ledger (M3 cap USD 1.00), replayed in `make check`
- **Gate:** `01_intake` and `02_classification` deterministic scenarios pass, except two scenarios deferred as a whole to M6 (owner decision 2026-12-16, changelog v1.1.5; tracked in `tests/bdd/test_feature_collection.py`): `02` "Multi-intent email is split into ordered subtasks" (its last step needs the drafter, M6.1; M3 unit-tests intents and subtask ordering) and `01` "Reply rate limit protects against mail loops" (needs the send gate, M6.3). `01` "Automatic emails never get a reply" is asserted through the single outbound-mail port (recording fake in M3). The classifier eval replay and the Bitext sample replay (accuracy ≥ 0.85) pass in `make check`; M3 live spend ≤ USD 1.00 per the committed ledger.

## M4 — KB & RAG
- [x] M4.0 Ledger phase: `evals.run.CURRENT_PHASE = "M4"`, phase cap USD 1.00 (expected M4 live spend: zero); the six `04` scenarios tracked as deferred in `tests/bdd/test_feature_collection.py`
- [x] M4.1 Author KB docs from `kb-outline/README.md` (drafted by the agent, no API call; owner review before M4.3), store under `kb/`, with `kb/glossary.yaml` and the statements register `kb/statements.yaml` (id, document, exact wording, class `engine` | `process`, source; owner 2026-12-17, changelog v1.1.6): each `engine` entry is matched by a test against the policy files (value and unit); any amount, percentage, duration or deadline in a KB document that is in neither class fails; approval bands (USD 200 / 2,000) and the auto-execution allowlist appear in no buyer-facing document; a superseded document is excluded by its explicit `superseded` status and contributes no register entry
- [x] M4.2 Ingestion pipeline: Markdown parse (`markdown-it-py`), section chunking, deterministic contextual headers (document title + section path + effective dates), bge-m3 embeddings, FTS. Split: M4.2a untrusted-document extraction in a killable child process with DOCX/XLSX text for email attachments (see the note below); M4.2b ingestion. Docling and DOCX/PDF as KB sources are in M7.3 (owner 2026-12-17)
- **Note (M4.2b, owner review 2026-12-17, changelog v1.1.7):** one section is one chunk. The KB is about 4,500 words in about 80 sections, so there is no splitting and no overlap unless a section exceeds the model limit; a table stays whole. The documents are not padded to make the corpus larger.
- **Note (M4.2, document extraction, M3 gate round 2):** parse untrusted documents in a killable subprocess (terminate on timeout); until then one stuck PDF disables PDF text until the worker restarts (gate M3 round 2).
- **Done (M4.2a, 2026-12-17):** PDF, DOCX and XLSX text is extracted in one child process per document (`agent.normalize.extract_child`), killed with its process group on timeout (10 s) or output over 4 MiB, at most 2 at once, with 1 GiB address space and 20 CPU-seconds set by the child on itself, an allowlisted environment and a zip pre-check for DOCX/XLSX (1000 entries, 50 MiB declared, ratio 100); `attachment.extraction_failed` gains the reason `unsafe_archive`. The M4.2 box is ticked with M4.2b.
- **Done (M4.2b, 2026-12-17):** package `packages/rag` (documents, chunking, embedding, models, ingest), migration `0004_kb`, `make kb-ingest`. The corpus gives 88 chunks (one per non-empty section, none split, largest 292 estimated tokens). Known limit: inside a split section the 500-token budget counts the text without the context header, so a part of an oversized section can pass 500 by the header size (about 35 tokens); no real document is affected. TEI flags and measured memory: changelog v1.1.10.
- [x] M4.3 Hybrid retrieval with RRF + rerank + validity filter (inside each branch, before fusion) + threshold; `kb_search` tool; retrieved text is wrapped and neutralised like untrusted email (`<retrieved_document>`); an unavailable embedder or reranker is a typed result, never an empty one; a superseded document contributes no retrievable chunk (test). Starts only after the owner's review of the M4.1 documents
- **Done (M4.3, 2026-12-17):** `rag.rerank`, `rag.retrieval` (exact dense scan over the valid chunks, OR full text over bound terms, weighted RRF, one rerank call, threshold, cap 6, typed `unavailable`), `agent.tools.kb_search`. Open: the reranker needs about 3 s per query-document pair on CPU (candle backend), so one live query takes about a minute; see changelog v1.1.11. The scenario-level retrieval steps of `04` run from the committed cache and land with M4.4.
- [ ] M4.4 KB QA eval set (240 questions: test split 150 incl. 30 unanswerable, dev split 90 incl. 18 unanswerable; typos, German and French in both; at least half of the unanswerable questions are in-domain near-misses; written by a subagent that sees only the outline and the section titles; labels checked by a separate subagent) + retrieval metrics on `kb_search`'s final output (after the threshold and the cap of 6), with false abstention and a breakdown by language and typo / clean; committed embedding and rerank cache (model + text hash; a miss is a failure; at most 4 MB), replayed in `make check` without TEI
- **Note (M4.4, owner review 2026-12-17, changelog v1.1.7):** the eval report opens with the corpus size (documents, sections, tokens) and reports recall@1 and recall@3 beside recall@6. The gates in eval.md stay as they are.
- **Gate:** the retrieval step of each `04_knowledge_rag` scenario passes as an M4 test (the DAP question returns a chunk of the Incoterms guide above the threshold; no chunk of Claims & Returns v4 is returned; the Antarctica question returns nothing; the Spanish question returns chunks of v5; the full-text branch contributes the `6912` chunk and `kb_search` returns no product record); the six scenarios themselves are deferred as a whole to M6 (owner decision 2026-12-17, changelog v1.1.6; tracked in `tests/bdd/test_feature_collection.py`). Retrieval gates in eval.md are met on the **test** split, run once with parameters tuned on the dev split only; M4 live spend ≤ USD 1.00 per the committed ledger.

## M5 — Graph, SOPs, HITL
- [ ] M5.1 `ticket_graph` nodes per plan §4.1 with AsyncPostgresSaver; graph_version
- **Note (M5.1, owner ruling 2026-12-17 at the M3 merge):** no inbound buyer message may end without an effect on a ticket or a flag a human can see; this covers the reply that arrives while its ticket is being closed (see the M5.1/M7 note below).
- **Note (M5.1, owner ruling 2026-12-17 at the M3 merge):** a threaded automatic mail gets its own event `message.auto_ignored` on the ticket.
- **Note (M5.1, M3 gate round 1):** do not hold row locks across model or tool calls once live models run (today the worker job locks the message row for the whole graph run, and rows locked by a node stay locked until the job commits, model calls included).
- **Note (M5.1/M7, M3 gate round 4):** a message of the ticket's buyer that reaches a ticket closed between webhook and worker (today: a ticket created by automatic mail that the buyer replied onto while it was still `new`; from M7 also a human closing it) is classified but nothing is applied and no human sees it. Move such a message to a new linked ticket in the worker, as the webhook does for closed tickets, or flag it with an event.
- [ ] M5.2 SOP registry (YAML) + `run_sop` subgraph with allowlists and step budget; binds `12_erp_integration` "ERP unavailable routes to humans"; every SOP id in the M3 intent → SOP map (`intent_map.yaml`) must exist in the registry (test)
- **Note (M5.2, owner ruling 2026-12-17 at the M3 merge):** a contact-lookup outage on a threaded reply is retried with backoff; if it still fails the message is flagged `lookup_unavailable`, not `unverified_reply`.
- **Note (M5.2, owner ruling 2026-12-17 at the M3 merge):** a message from a verified contact of the ticket's buyer is never closed without a reply or a human, even when the classifier says `auto_reply_or_noise`; silent closing stays header-based.
- **Note (M5.2, owner review 2026-12-17, changelog v1.1.7):** a request to change the delivery address is handed to a human until the tool supports it (commerce-mcp refuses an address change today); the KB says such a change is checked and handled by our team.
- [ ] M5.2b Credit note as the default resolution below USD 500 (spec Q1; owner 2026-12-17): the SOP proposes a credit note for a claim below USD 500, with a policy or SOP test; the `kb/statements.yaml` entry (class `process`, `pending`) then moves to class `engine`.
- [ ] M5.3 Risk gate (pure function) + property tests
- [ ] M5.4 `await_approval` interrupt, approval API, token minting, resume, revalidate
- [ ] M5.5 Escalation paths (R4, sanctions, BEC), takeover
- [ ] M5.6 SLA cron (remind/reassign/holding reply)
- [ ] M5.7 Sweeper: periodic worker job re-enqueues inbound messages with `processed_at IS NULL` older than N minutes (owner 2026-12-17; webhook redelivery covers the provider path until then)
- **Note (M5, owner ruling 2026-12-17 at the M3 merge):** commerce-mcp runs as a service in the compose file before the worker calls tools at runtime.
- **Note (M5, owner ruling 2026-12-17, third set):** messages not from the ticket's buyer (not verified as a contact of `tickets.buyer_id`: unverified, unknown or cross-buyer senders) are excluded from model context and from quoted text in replies.
- **Gate:** `03`, `05`, `06`, `07` deterministic scenarios pass, including worker-kill resume test.

## M6 — Drafting & guards
- [ ] M6.1 Drafter (Sonnet) with citations, language handling, glossary protection
- [ ] M6.2 Input guards (injection, BEC, sanctions) and output guards (grounding, commitments, PII, internal data, tone)
- [ ] M6.3 Send gate by autonomy; outbound email with threading headers via Mailpit
- **Note (M6.2, owner ruling 2026-12-17, KB statements register):** the grounding guard treats a `process` statement of `kb/statements.yaml` as support for describing practice, never for a promise of outcome.
- **Note:** Once outbound replies exist, decide whether our reply stops the first-response clock (owner 2026-12-17).
- **Note (M6.3, M3 gate round 1):** the reply address must be the verified sender address of the message (the address `verify_sender` accepted), not `messages.from_addr` (with several `From` headers the stored value is not a verified address).
- **Note (M3 gate round 1; before a real mailbox is connected):** the provider adapter strips inbound `Authentication-Results` carrying our authserv-id, and `EMAIL_AUTHSERV_ID` has no public default.
- **Note (M6, owner ruling 2026-12-17, third set):** messages not from the ticket's buyer are excluded from model context and from quoted text in replies.
- **Gate:** `08`, `09` deterministic scenarios pass; deferred from M3 (changelog v1.1.5): `02` "Multi-intent email is split into ordered subtasks" and `01` "Reply rate limit protects against mail loops" pass; `06` "Small in-policy claim is auto-approved within the L3 band" passes as a whole (evidence from M3.8, reply from M6.1); every send goes through the single outbound-mail port introduced in M3, and `01` "Automatic emails never get a reply" is re-run against Mailpit. Deferred from M4 (owner decision 2026-12-17, changelog v1.1.6), all six scenarios of `04_knowledge_rag` pass as a whole: "Answer cites the supporting chunks", "Superseded policy versions are never retrieved", "Unanswerable question does not use model memory" (its routing to `human_review` with reason `no_grounding` needs the M5 graph), "Multilingual query retrieves English policy", "Hybrid search finds exact codes that dense search misses" (its `get_product` step needs the runtime tool call of M5), "Grounding guard catches an unsupported claim".

## M7 — Console
- [ ] M7.1 Next.js app: auth, inbox, ticket case file (messages, classification, actions, guard reports, trace link)
- [ ] M7.2 Approval queue + decision UI (approve/edit/reject/takeover) with evidence panel
- [ ] M7.3 KB admin (upload, publish, reindex) + autonomy settings. Note for the auto-execution allowlist (owner, 2026-12-16): the vision category that makes a photo count as evidence is model output from an attacker-supplied image; an owner decision is needed before any claim type is allowlisted; M3 gate round 1: photo evidence is counted per ticket, not per claim (two claims on one ticket share the same photos), to be decided in the same owner decision. KB sources other than Markdown (owner 2026-12-17): Docling for uploaded PDF/DOCX (layout-aware, tables), parsed in the killable child process of M4.2a; M4 ingests Markdown only. Evidence requirements for shortage, wrong-item and quality claims (the `kb/statements.yaml` entry "quality claims need defect samples" is class `process`, checked by the human approver) need the same owner decision before any of them is allowlisted
- **Note (M7, owner ruling 2026-12-17, changelog v1.1.8):** care attributes on products (dishwasher, microwave and similar), if wanted later: product care facts come from product data, not the KB; `kb/care-instructions.md` only points to the specification of the product.
- [ ] M7.4 Playwright e2e: approve a refund end-to-end
- **Note (M7, owner ruling 2026-12-17, third set):** the review queue lists flagged tickets (`unverified_reply`, `cross_account_reference`); a flagged ticket keeps its status, so the flag is the only signal.
- **Gate:** Playwright suite green; manual demo script `docs/demo.md` runs in < 5 minutes.

## M8 — Resilience, observability, evals
- [ ] M8.1 Model router fallback, circuit breaker, budgets; tool timeouts
- [ ] M8.2 OTel GenAI spans → Langfuse; Presidio redaction; Grafana dashboards
- [ ] M8.3 Golden set (300) + redteam (≥ 80) + harness + judges validated
- [ ] M8.4 τ²-bench adapter
- [ ] M8.5 On-demand live run (was `nightly-live.yml`; owner decision 2026-12-16, changelog v1.1.5: no scheduled or CI job calls a real model; `make test-live` behind the cost ledger)
- **Gate:** `10`, `11` scenarios pass; first full eval report with all hard gates at 0.

## M9 — Deploy
- [ ] M9.1 Production compose (incl. Odoo restored from seed dump, Odoo UI not public) + Caddy + healthchecks; `release.yml` (GHCR, SSH deploy, migrate, smoke, rollback)
- [ ] M9.2 Backups (pg_dump nightly to S3), log retention, secrets via SOPS
- [ ] M9.3 Portal chat (P3) with SSE
- [ ] M9.4 README with architecture diagram, demo GIF, eval results table
- [ ] M9.5 Small connection pool for commerce-mcp lock connections (round-3 finding 2: NullPool opens a connection per lock retry); integration test that stalls a real Postgres connection (TCP proxy) (delta-gate finding 4, deferred by the owner); owner, 2026-12-16 (lock stall known limitation): run the lock statements (try-lock, commit, unlock) on the raw asyncpg driver so the bound is exact (no SQLAlchemy 2 s graceful close, `LOCK_DRIVER_GRACE`), terminate a connect that completes after the deadline, and no error traceback for a deliberate terminate
- [ ] M9.6 Runtime reranker on a CPU-only server (owner ruling 2026-12-17/18; the demo server has no GPU): decide with measurements before the public deployment between the ONNX export on CPU (measured 2026-12-18 on the development machine: about 0.65 s per pair, about 11 s for one `kb_search` with 20 candidates), a smaller multilingual reranker, or reranking fewer candidates. A change of model or of `rerank_k` is a retrieval change and needs a new test sample (M4.4 rule).
- **Gate:** public demo URL with seeded data; release pipeline tested with a rollback drill.
