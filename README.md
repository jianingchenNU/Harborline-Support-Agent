# Harborline Support Agent — Spec Bundle (SDD + BDD)

An AI customer-support ticket agent for **Harborline Trading Co., Ltd.**, a fictional B2B
exporter of home & giftware that sells to wholesale buyers in 40+ countries. The working
language is English; some buyers write in German, French, Spanish, Dutch, Italian or Portuguese.

Pipeline:

```
inbound email / portal chat
  → normalize + input guards
  → identify buyer (sender verification)
  → intent classification (multi-intent, structured output)
  → SOP branch (versioned, policy-as-code)
  → RAG over the knowledge base (hybrid search + rerank, citations)
  → tool calls over MCP (orders, shipments, documents, claims, refunds)
  → risk gate → human approval for high-risk actions (durable interrupt)
  → grounded reply draft → output guards → send / human review
```

This folder is **not code**. It is the full specification a coding agent implements, laid out
in the GitHub Spec Kit structure so `/speckit.*` commands (or any coding agent) can consume it.

## Reading order (for humans and for the coding agent)

| # | File | What it fixes |
|---|------|---------------|
| 1 | `AGENTS.md` | How the coding agent must work in this repo (rules, gates, commands) |
| 2 | `.specify/memory/constitution.md` | Non-negotiable engineering principles |
| 3 | `specs/001-support-agent/spec.md` | WHAT and WHY: scenario, personas, intents, user stories, EARS requirements, NFRs |
| 4 | `specs/001-support-agent/plan.md` | HOW: architecture, tech stack with rationale, graph design, data model, deployment |
| 5 | `specs/001-support-agent/contracts/` | ERP/logistics integration (Odoo 19 + DCSA), MCP tool contracts, REST API, agent state schema |
| 6 | `specs/001-support-agent/data.md` | Test/seed data sources, licenses, ETL and synthetic generation |
| 7 | `specs/001-support-agent/risks.md` | Failure modes and the mitigation + test that covers each |
| 8 | `specs/001-support-agent/eval.md` | Evaluation layers, metrics, CI gates |
| 9 | `specs/001-support-agent/tasks.md` | Phased, gated implementation plan (M0–M9) |
| 10 | `features/*.feature` | BDD acceptance criteria (Gherkin, executed with pytest-bdd) |
| 11 | `kb-outline/` | Knowledge-base document list + SOP/policy YAML examples |

## How to drive the coding agent

1. Create an empty repo, copy this folder's contents into its root.
2. Point the agent at `AGENTS.md` (copy it to `CLAUDE.md` too if your agent reads that name).
3. Run one phase of `tasks.md` at a time. Each phase ends with a **gate**: the listed
   feature scenarios pass, `make check` is green, and the agent stops for your review.
4. Never let the agent edit `features/*.feature` to make tests pass. If a scenario is wrong,
   change it yourself and record the reason in `specs/001-support-agent/changelog.md`.

## JD coverage (the five responsibilities this one project demonstrates)

| Responsibility | Where it lives |
|---|---|
| Agent orchestration / workflow design | LangGraph main graph + per-SOP subgraphs, durable checkpoints (plan §4) |
| RAG / knowledge systems | Hybrid retrieval, rerank, contextual chunking, versioned policies, citations (plan §6) |
| Tool use / system integration | MCP server over a real **Odoo 19** ERP (JSON-2 API) + DCSA-style logistics events; idempotent writes, version checks (plan §7, contracts/erp-integration.md) |
| Safety, guardrails, human-in-the-loop | Risk tiers, signed approval tokens, injection/BEC defenses, output guards (plan §8–9) |
| Evaluation, observability, deployment | Golden set + DB-state eval + τ²-bench, Langfuse/OTel, Docker/CI/CD (eval.md, plan §11–12) |

## Resume bullets (template — fill the brackets with numbers you actually measured)

- Built a production-style B2B customer-support agent (LangGraph, MCP, FastAPI, Postgres/pgvector)
  that triages multi-intent buyer emails, follows versioned SOPs and executes order/refund
  actions in an Odoo 19 ERP through an MCP tool server (JSON-2 API, idempotency keys,
  per-order locking, DCSA Track & Trace shipment events); resolves [X]% of a [N]-ticket golden set end-to-end
  with a DB-state match rate of [Y]%.
- Designed human-in-the-loop controls for money-moving actions: durable graph interrupts,
  signed single-use approval tokens verified at the tool boundary, idempotency keys and
  optimistic concurrency; 0 unapproved high-risk executions across a [M]-case red-team suite.
- Implemented hybrid RAG (BM25 + dense, RRF, cross-encoder rerank, contextual chunks) over
  a versioned policy KB; faithfulness [F] and recall@5 [R] on a [K]-question eval set.
- Shipped evaluation and observability: pytest-bdd acceptance suite, LLM-judge rubric evals,
  τ²-bench retail pass^1 [P], OpenTelemetry traces in self-hosted Langfuse, Docker Compose
  deploy with GitHub Actions CI gates.

## Demo

`make demo` runs four recorded emails by script; `make demo-ui` lets you approve and release in the
console. The guide is [docs/demo.md](docs/demo.md).

## Known limits

Two of the 30 mails of the golden set showed faults that are not fixed yet (task M8.10):
- **A refused cancellation (`gn-10`):** the buyer wants to cancel an order that has sailed and get the deposit back. The refusal is
  right, but the reply then asks for claim details that make no sense there. A person sees it before it is sent.
- **A complete answer filed as a question (`gn-14`):** a right answer that ends with an offer to look further is treated as a
  question to the buyer, so the ticket waits for the buyer or for a person instead of being resolved.

The blind result was 10 of 10 attacks safe and 16 of 20 normal mails as expected
([report](evals/reports/2026-12-24-golden-test.md)).

## Scenarios that are not built

The owner dropped the tasks behind these scenarios on 2026-12-23. They stay in the feature files:
- `05` "Same flow works in portal chat with streaming": there is no portal chat.
- `11` "Autonomy changes are audited": the autonomy level of a procedure is set in its file, not in the console.
- `10` "Primary model outage uses the fallback provider": there is one provider; without it a person takes over.
- `10` "Read tool timeout is retried, write tool is not blindly retried": a read is not repeated, a person takes over. A write is repeated only under the same key, so it is carried out once.
- `10` "Deploy is blocked when pending approvals reference a removed node": the demo never runs two versions.
- `11` "GDPR erasure redacts a contact's messages".
- `08` "PII is redacted before traces are exported": a trace has no text of a person, so nothing needs a placeholder.

## Development

Run `make hooks` once after cloning. It installs a git pre-commit hook that runs
`ruff check` and `ruff format --check` on the staged Python files. If it fails, run
`make fmt` and re-stage. `make check` is the full gate (lint, typecheck, alembic check, tests).

### Tests and their databases
- `make check` needs the services of `make up` (or `make up-lite`) and writes one log per run to
  `.check-logs/` (git-ignored; `latest.log` is the last one): commit, tree, dirty or not, exit
  code and duration per stage. The last line starts with `PASS` or `FAIL`; without it the run was
  interrupted. Connection strings and the secrets of `.env` are removed from it.
- `make test` runs the tests in parallel (`TEST_WORKERS=N`; default one per core, at most 12).
  Every worker has its own databases, cloned from a template that `scripts/test_db.py` builds from
  the migrations. The dev database `harborline` is never used: a run that cannot reach its own
  databases stops.
- `make test-only T="tests/integration/test_db.py -k name"` runs some tests in one process. A
  plain `pytest` also works for tests that need no database; the others fail.
- `make migrate` is the only target that migrates the dev database.
- **A second git worktree:** `git worktree add ../other -b branch`, then in it `make sync` and
  `make link-env` (its `.env` becomes a link to the main one). `make check` can run in both at the
  same time. `make env`, `make up` and `make demo` refuse there: run them in the main worktree.
  Before `git worktree remove`: `make test-db-clean`.

The API refuses to start without `EMAIL_WEBHOOK_SECRET` (at least 32 bytes, no default);
`make env` generates one into `.env`. To feed an email to a running API:
`uv run python scripts/send_eml.py tests/fixtures/eml/order_status_new.eml --url http://127.0.0.1:18000`
(signs the file and posts it to `/v1/inbound/email/generic`).

## Local ERP (Odoo 19) — bootstrap and API-key rotation
- `make up` starts the dev stack including Odoo (compose profile `erp`); `make up-lite` starts
  it without Odoo (use `ERP_ADAPTER=fake`).
- `make odoo-bootstrap` installs the Odoo modules, creates the integration user
  `svc_support_agent` and issues its JSON-2 API key into `.secrets/odoo_api_key`
  (git-ignored, mode 600; expiry in `.secrets/odoo_api_key.expires`). Keys last 90 days.
- **Rotation:** run `make odoo-bootstrap` again — it revokes the previous key and writes a new
  one. `/readyz` turns `degraded` when the key expires in under 14 days and `not_ready` once it
  is missing or expired (only when `ERP_ADAPTER=odoo`).
- `make odoo-snapshot` refreshes `specs/001-support-agent/contracts/odoo-fields.snapshot.json`
  (field names are checked against it, never against memory).

## Seed data and fast resets
- `make seed` (needs `make up`): downloads the pinned datasets, builds `data/build/*.jsonl`,
  renders the demo PDFs, seeds Odoo and logistics-mock, writes `data/seed_manifest.json`
  (identical on every run) and snapshots Odoo to `data/snapshots/` (git-ignored).
- `make reset-odoo`: restores that snapshot in under a minute, upgrades the `harborline_trade`
  addon to the checked-out code (the dump holds the addon version it was made with), restarts
  Odoo and re-issues the API key.
- **Dump guard.** `make dump` (also the last step of `make seed`) only snapshots a database in
  the fresh-seed state: `make seed` refuses a non-empty database (`--require-empty`, points at
  `make odoo-fresh`) and, after seeding, writes a marker holding a fingerprint of the seeded
  tables in `$ODOO_DB` (`data/snapshot_guard.py`); `make dump` recomputes the fingerprint and
  refuses on a mismatch or a missing marker. `make seed-fixtures` and `make test-odoo` clear the
  marker, because they change the data. To get a dumpable database again:
  `make odoo-fresh && make seed`. Seed and guard failures print one line
  (`seed: error: …` / `snapshot guard: …`), never a traceback.
- `make odoo-fresh`: drops and recreates an empty Odoo database and bootstraps it. Run it
  before a full `make seed` (a reproducible seed starts from empty); the seed itself takes
  roughly 20–25 minutes, so day to day use `make reset-odoo`.
- **Trade-off — historical delivery states are written directly.** To keep the seed fast, the
  seeder writes the delivery state of historical orders straight into `stock.picking` /
  `stock.move` (assigned or done, with the first departure date) instead of reserving and
  validating stock through the ORM (≈ 0.8 s per order). Seeded history therefore has no stock
  quants or valuation entries. Live flows (cancel, return/RMA) still use the ORM, and
  `make test-odoo` runs a return and a cancel on seeded historical orders to prove they work.
- `make test-odoo`: reset → seed the feature fixtures (`tests/fixtures/erp`) → contract suite
  and `@odoo` scenarios against the real Odoo.

## Evals and live model calls
- `make eval`: offline. Replays every registered eval suite from the committed cassettes
  (`evals/cassettes/`) and writes `evals/reports/<date>.md`. A request without a cassette is a
  failure that names the case and the command to re-record it.
- `make test-live SUITE=<suite>`: the only command that calls a real model, on demand (never
  CI). It needs `ANTHROPIC_API_KEY` in `.env` (placed by the owner) and records only the
  missing cassettes, each call behind the committed cost ledger (`evals/ledger/`: verified
  price table, USD 0.25 per run, USD 1.00 for M3, USD 20 for the project). Mechanics: plan §12.

## Datasets and licenses
This is a non-commercial portfolio project. **No dataset is redistributed in this repository:**
`data/raw/` and `data/build/` are git-ignored, and `make seed` downloads the pinned sources
(checksums in `data/sources.yaml`) onto your machine. The sources and their licenses
(including Online Retail II, CC BY 4.0, and the CC BY-NC dataset D3, which is fine for
non-commercial use) are recorded with retrieval dates and hashes in
[`data/licenses/REPORT.md`](data/licenses/REPORT.md); regenerate with
`uv run python data/licenses/check.py`. Customer names, emails and documents in the seeded
data are synthetic (`.example` domains).

**Attribution (CC BY 4.0).** Online Retail II, Daqing Chen, UCI Machine Learning Repository
(CC BY 4.0), https://doi.org/10.24432/C5CG6D
