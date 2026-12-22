# Implementation Plan 001 — Architecture & Technical Design

Status: Draft v1.1 · Pairs with `spec.md` v1.1 · v1.1 change: system of record is Odoo 19 Community (was a self-designed ERP mock); logistics is a separate DCSA-style service. Details: `contracts/erp-integration.md`.

## 1. Architecture overview

```mermaid
flowchart LR
  subgraph Channels
    EM[Email provider<br/>inbound webhook] --> API
    PC[Buyer portal chat<br/>SSE] --> API
  end
  subgraph Core
    API[apps/api<br/>FastAPI] -->|enqueue| Q[(Valkey queue)]
    Q --> W[apps/worker<br/>arq + LangGraph]
    W <--> CP[(Postgres<br/>checkpoints)]
    W --> RAG[packages/rag<br/>hybrid retrieval]
    RAG <--> PG[(Postgres 17<br/>pgvector + FTS)]
    W --> POL[packages/policy<br/>rules engine]
    W -->|MCP streamable HTTP| MCP[services/commerce-mcp]
    MCP --> ODOO[Odoo 19 Community<br/>JSON-2 API + harborline_trade addon]
    MCP --> LOG[services/logistics-mock<br/>DCSA Track & Trace 2.2 events]
    MCP --> MDB[(mcp schema<br/>idempotency, token jti, locks)]
    W --> LLM[Model gateway<br/>Claude Sonnet/Haiku 5.5<br/>fallback provider]
    W --> TEI[TEI: bge-m3 embed<br/>+ bge-reranker-v2-m3]
    W --> S3[(MinIO / S3<br/>raw MIME, attachments)]
    W --> OUT[Outbound SMTP<br/>Mailpit dev / provider prod]
  end
  subgraph Humans
    CON[apps/console<br/>Next.js] --> API
  end
  W -. OTel .-> LF[Langfuse self-hosted]
  API -. OTel .-> LF
  API & W -. metrics .-> PR[Prometheus/Grafana]
```

Key decisions:
1. **Workflow + bounded agent hybrid.** Outer LangGraph is deterministic; inside each SOP
   node a small tool-calling loop with an allowlist and a step budget.
2. **One Postgres** for app data, LangGraph checkpoints, pgvector and full-text search.
3. **MCP as the integration boundary** to the ERP, so tools are reusable by other agents
   (and by Claude Desktop for demos) and safety checks live server-side.
4. **Approval tokens** make HITL enforceable at the tool boundary, not only in the graph.
5. **A real ERP behind a port.** Odoo 19 is the system of record; `ErpGateway` hides it so
   CI runs against an in-memory fake and nightly runs against Odoo. Odoo has no idempotency
   or approval concept, so commerce-mcp adds them (`contracts/erp-integration.md`).

## 2. Tech stack (choices, why, alternatives considered)

| Concern | Choice | Why | Rejected alternatives |
|---|---|---|---|
| System of record (ERP) | **Odoo 19 Community** (self-hosted, LGPL-3), JSON-2 API, small custom addon | Real ERP data model (sale orders, pickings, invoices, credit notes, incoterms, payment terms); widely used by SME exporters; JSON-2 is Odoo's current external API | Self-designed ERP mock (v1.0, looks like a toy), ERPNext (good alternative, similar flow), SAP/NetSuite (not self-hostable) |
| Logistics data | `logistics-mock` service using **DCSA Track & Trace 2.2** event codes | In real export companies shipment events come from carriers/visibility platforms, not the ERP; DCSA is the container-shipping event standard | Storing ETA as a plain ERP field |
| Language/runtime | Python 3.12, `uv` workspaces | Agent ecosystem is Python-first; uv is fast, lockfile-based | Poetry (slower), TS-only (weaker eval/ML tooling) |
| API | FastAPI + Pydantic v2 + SQLAlchemy 2 async + Alembic | Industry default, typed boundaries | Django (heavier), Litestar (smaller ecosystem) |
| Orchestration | **LangGraph 1.x** (pin latest 1.x at M0), `AsyncPostgresSaver` | Durable execution, `interrupt()`/`Command(resume=…)` HITL, subgraphs, checkpoint history for audit; most widely used for production agent graphs | Temporal (excellent durability but more infra; consider if workflows grow beyond agent runs), OpenAI Agents SDK / PydanticAI (lighter, weaker durable HITL), CrewAI (multi-agent roleplay not needed) |
| Tool protocol | **MCP**, spec revision 2026-07-28, official Python SDK `mcp==2.3.0` (stateless Streamable HTTP, JSON responses; §2.1); client: the SDK's `mcp.Client` directly, behind `agent.tools.mcp_caller` (§7) | Stateless core scales behind a plain load balancer; standard tool contracts | Direct REST calls from nodes (no reuse, safety logic scattered); `langchain-mcp-adapters` (0.3.2 requires `mcp<2` and cannot pass a per-call `_meta`; researched 2026-12-16, §2.1) |
| LLMs | Claude Sonnet 5.5 (`claude-sonnet-5-5`) for SOP reasoning + drafting; Claude Haiku 5.5 (`claude-haiku-5-5`) for classification, guards, translation; vision for photos; fallback provider configurable | Strong tool use and instruction following; cheap fast tier for high-volume steps | Single-model setup (cost), local LLM (quality/latency on one GPU) |
| Model gateway / LLM client | Thin `ModelRouter` (role → chat model). The only real client is `langchain-anthropic==1.9.1` (`ChatAnthropic`, §2.1), built in one module (`agent.llm.live`) and used by `make test-live` inside a recording `CassetteChatModel` behind the cost ledger (§12). A running service has `MODEL_MODE=unavailable` (default), `replay` (committed cassettes) or `live`; `live` starts only with `RUNTIME_LIVE_MODELS=true` (default false, also in compose and `.env.example`; M5.0b, owner ruling A) and a `RUNTIME_LEDGER_PATH`, and wraps every model in a `MeteredChatModel` that reserves in the ledger before each call (suite `runtime`, same price table and caps). With the setting off no provider client is built, whatever keys are set. Timeout 60 s, no client retries (one reservation = one request); fallback provider and per-ticket budget meter come later | Swappable providers, uniform tracing; spend is bounded by construction | LangChain `init_chat_model` (hides which client is built; the static guard allows one import site), LiteLLM proxy (extra service; acceptable alternative) |
| Structured output | Native tool/JSON-schema structured output + Pydantic validation + 1 repair retry | Deterministic downstream code | Regex parsing |
| Embeddings | `BAAI/bge-m3` (1024-d, multilingual) served by Hugging Face TEI | Multilingual buyers, self-hosted, no per-token cost; runs on CPU, faster on GPU | Hosted embeddings (configurable via `EMBEDDINGS_PROVIDER`) |
| Reranker | `BAAI/bge-reranker-v2-m3` via TEI | Multilingual cross-encoder; big precision gain on policy text | Hosted rerank API (configurable) |
| Vector + lexical search | Postgres 17 + pgvector (HNSW, cosine) + `tsvector` full-text; RRF fusion in SQL | One datastore, transactional with doc versions | Qdrant/Weaviate (extra infra), Elasticsearch |
| Doc parsing | markdown-it for MD (M4); Docling for uploaded PDF/DOCX from M7.3 | Layout-aware parsing (tables in policies) | Unstructured (heavier), pypdf only (loses tables) |
| Queue / jobs | Valkey 9 (see §2.1) + `arq` (async), cron for SLA timers | Async-native, simple | Celery (sync-first), Kafka (overkill) |
| Object storage | MinIO (dev; Chainguard build, see §2.1) / S3 (prod) | Raw MIME + attachments | DB blobs |
| PII | Microsoft Presidio (analyzer+anonymizer) | Redact before traces/logs | Regex-only |
| Language ID | `lingua-py` (`lingua-language-detector==2.2.0`, §2.1), limited to en, de, fr, es, it, nl, pt, da, sv, zh; undecidable text counts as `en` | Accurate on short texts | langdetect |
| Email HTML → text, quote stripping | `inscriptis==2.9.0` for HTML → text; own quote/signature stripper in `agent.normalize.text` (§2.1) | Apache-2.0, layout-aware (blocks and `<br>` become lines, script/style dropped); the stripper must leave unquoted text byte-for-byte unchanged | `html2text` (GPL), `mail-parser-reply` (re-flows the text it keeps, §2.1) |
| Observability | OpenTelemetry SDK (GenAI semantic conventions) → **Langfuse** (self-hosted, OTel-native ingestion); Prometheus + Grafana; structlog JSON | Open-source, self-hostable traces + evals + prompt mgmt; standard OTel | LangSmith (SaaS, fine alternative), Phoenix |
| Evals | pytest + custom harness, LLM-judge rubrics, Langfuse datasets/experiments, τ²-bench adapter | Reproducible, CI-gated | Only ad-hoc manual review |
| BDD | `pytest-bdd` (Gherkin), tags `@deterministic @live @security @chat` | Same runner as unit tests | behave (separate runner) |
| Frontend | Next.js (App Router) + TypeScript + shadcn/ui + TanStack Query; SSE for live updates | Industry default for internal consoles | Streamlit (not production UX) |
| Auth | OIDC-ready; v1: email+password with Argon2 + JWT (short-lived) + refresh; RBAC roles | Simple, swappable for Auth0/Entra later | Building custom SSO |
| Email | `EmailChannel` adapter. v1 (owner, 2026-12-16): no real mailbox — inbound is `.eml` fixtures posted to the generic signed webhook (`contracts/rest-api.md`), a provider adapter can be added behind the same port; outbound through one outbound-mail port to Mailpit | Realistic, testable with .eml fixtures | IMAP polling only |
| Packaging/Deploy | Docker multi-stage images, Docker Compose (dev + single-VM prod) behind Caddy (auto-TLS); GHCR; GitHub Actions; optional Helm chart (P3) | "Actually deployable" on a USD 20–40/month VM | Kubernetes-first (overhead for a portfolio deploy) |
| Config/secrets | pydantic-settings, `.env` (dev), SOPS-encrypted env files or cloud secret manager (prod) | 12-factor | Secrets in compose files |

### 2.1 Infrastructure notes (M0, 2026-12-10; versions researched, pinned in `infra/compose.dev.yml`)
- **Langfuse v4 needs ClickHouse.** ClickHouse is accepted as an **observability-only exception**
  to Constitution X: it holds only trace/eval data, never business data, and runs only in the
  compose profile `obs` (`make up-obs`; off by default until M5). Langfuse shares our Postgres
  server (own database `langfuse`), Valkey and object store. The app exports OTel spans with a
  switchable exporter (`OTEL_EXPORTER=none|console|otlp`), so no code changes when obs is on/off.
- **MinIO community edition is archived** (no maintained official image). Dev uses
  `cgr.dev/chainguard/minio` (maintained; free tier publishes only `latest`, so pinned by digest).
  Prod uses any S3-compatible store.
- **Valkey 9.2.2** (latest stable). arq 0.28 uses only basic commands (WATCH/MULTI/EXEC, PSETEX,
  ZADD, ZRANGEBYSCORE, INCR; no Lua/EVAL) and Langfuse requires Valkey ≥ 8, so 9.x is compatible.
  A worker smoke test (enqueue → run) against Valkey guards this; fall back to 8.1.x if it fails.
  Valkey runs with `maxmemory-policy noeviction` (required by Langfuse; also protects arq jobs).
- **TEI (bge-m3 embed + bge-reranker-v2-m3 rerank) runs in compose profile `rag`, off by default**
  (`make up-rag`) until M4, when it joins the default `make up`. Each TEI container has a
  `mem_limit` (`TEI_MEM_LIMIT`, default 4g; re-measure in M4). Reason: on CPU each model needs
  several GB of RAM and a ~2 GB first download, which M0–M3 do not use (a `make up` pulling the
  models crashed the dev box during M0). Model revisions are pinned by Hugging Face commit SHA.
- **CPU reranker: ONNX export, provenance** (owner ruling 2026-12-18: "repin the compose CPU
  service to the ONNX revision 899034cc25aaef83055f54eedb14cb51a3a0601f. Record its provenance
  in plan §2.1 and the changelog (unmerged pull request in the official repository, individual
  contributor, Apache-2.0, pinned by commit), and keep a make target that re-runs the 100-pair
  comparison against the official weights so the equivalence can be re-checked."). The official
  repository `BAAI/bge-reranker-v2-m3` has no ONNX weights on `main`, so TEI's CPU image falls
  back to candle. The compose service `tei-rerank` is pinned to commit
  `899034cc25aaef83055f54eedb14cb51a3a0601f`: pull request #63 of that repository, "Add exported
  onnx model 'model.onnx'", opened 2026-08-26, unmerged, by an individual contributor (not
  BAAI), exported with the Sentence Transformers backend-export Space, Apache-2.0 like the
  model. Its parent is `main` `953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e`; it is pinned by commit,
  never by branch. TEI 1.10.1 serves it through ONNX Runtime on CPU.
  Measured 2026-12-18 on 100 real dev question/section pairs: ONNX about 0.65 s per pair in
  repeated runs (0.23 s in the best run), candle 1.98 s, largest score difference 0.00012. GPU
  image `120-1.10.1` (service `tei-rerank-gpu`, official weights, half precision): 0.01 s per
  pair, largest difference to CPU ONNX 0.00017 (on pairs with low scores), about 1.5 GB VRAM
  after load.
  **Runtime and eval cache use the same backend** (owner ruling 2026-12-18, closing the
  evaluation design: "Rebuild the cache from the CPU ONNX service (the runtime backend), dev
  and test. make kb-rerank-compare stays as a report of the gap to the official weights with
  tolerance 0.005; it is a drift alarm, not a precondition. Record in plan §2.1 that the
  runtime and the cache both use the ONNX export, and that TEI's candle backend uses an
  approximate GeLU."). The runtime reranker and the committed eval cache (`evals/kb/cache`)
  both use the ONNX export, commit `899034cc25aaef83055f54eedb14cb51a3a0601f`, on CPU through
  ONNX Runtime; this replaces the earlier cache of GPU scores of the official weights. TEI's
  candle backend, which serves the official weights on CPU and on GPU, uses an approximate
  GeLU; TEI logs at start-up: "GeLU + tanh approximation will be used instead of exact GeLU …
  which might lead to subtle differences with Transformers". Measured 2026-12-18 with the
  short reranker input of §6 on 100 dev question/section pairs, largest absolute score
  difference:

  | pair of services | largest difference |
  |---|---|
  | CPU ONNX vs GPU candle, full precision (official weights) | 0.0035 overall; 0.0012 among pairs below 0.05 |
  | CPU ONNX vs CPU candle (official weights) | 0.0033 |
  | CPU candle vs GPU candle (official weights) | 0.0004 |
  | GPU candle, half precision vs CPU ONNX | 0.0045 |

  No PyTorch (Transformers) reference was run, so which of the two backends is closer to the
  exact model is not measured. `make kb-rerank-compare` (`evals/kb/rerank_compare.py`) is a
  drift alarm on the gap of the CPU ONNX service to the official weights, not a precondition
  of tuning or of the test run: 100 dev pairs (fixed seed, up to half of them a question with
  its own gold section) to both services, model revisions from `/info`, seconds per pair,
  largest absolute score difference overall and among pairs below 0.05, non-zero exit above
  the tolerance of 0.005.
  CPU ONNX timing on the idle development machine: 0.08–0.13 s per pair, 1.4–2.6 s of
  reranking for one search with 20 candidates; this is what a live search should expect on
  comparable hardware. The 0.65 s per pair above (about 11 s for 20 candidates) was measured
  while other jobs were running on the machine.
- **arq 0.28 requires redis-py < 6**, so the workspace pins redis-py 5.x. Revisit if arq blocks a
  redis-py or Valkey upgrade (alternatives then: Valkey-native client, or another async queue).
- **MCP SDK `mcp==2.3.0`** (researched 2026-12-14, latest stable). SDK v2: `FastMCP` is renamed
  `MCPServer`; protocol revision 2026-07-28 removes `initialize` and sessions, so commerce-mcp
  runs stateless with JSON responses behind its own bearer check and the SDK Host allow-list
  (contracts/mcp-tools.md "Transport").
- **MCP client (M3.6, researched 2026-12-16).** The agent uses the SDK's `mcp.Client` directly:
  `Client.call_tool(name, arguments, *, meta=...)` of `mcp==2.3.0` passes a per-call `_meta`.
  `langchain-mcp-adapters` (named here until v1.1.5) is not used: 0.3.2 requires `mcp<2` and
  has no way to pass `_meta`, which commerce-mcp needs on every account call. A static test
  keeps it out of every `pyproject.toml` and import. `jsonschema==4.26.0` (already locked as a
  dependency of `mcp`) is a direct dependency of `harborline-agent`: the caller validates
  proposed arguments against the tool's input schema before anything is sent (§7).
- **`pyjwt[crypto]==2.15.1`** (researched 2026-12-14, latest stable) for the Ed25519 approval
  tokens verified by commerce-mcp (M2.3).
- **`aiobotocore==3.10.0`** (researched 2026-12-16, Apache-2.0; used directly, not aioboto3)
  is the S3 client of `common.storage.S3ObjectStore`: path-style addressing, and
  `request_checksum_calculation` / `response_checksum_validation` = `when_required` because
  botocore ≥ 1.36 otherwise sends default CRC checksums that third-party S3 stores may refuse
  (boto/boto3 issue 4392). Proven against the Chainguard MinIO of `compose.dev.yml` by
  `tests/integration/test_storage_minio.py`. `apps/api` also depends on `arq==0.28.0` (it
  enqueues the inbound jobs).
- **LLM client pin (M3.7, researched 2026-12-16).** `langchain-anthropic==1.9.1` (class
  `ChatAnthropic`; structured output through `with_structured_output(schema,
  method="json_schema", include_raw=True)`), compatible with the locked `langchain-core==1.9.4`;
  it brings the `anthropic` SDK 2.22.0. Why: the one provider client of the project, needed
  only to record cassettes (`agent.llm.live`, the only module that may import it; a `make check`
  test enforces that). Constructor parameters checked against the installed source: `model`,
  `max_tokens`, `api_key`, `timeout`, `max_retries`; the request payload then holds `model`,
  `max_tokens` and `messages` (no sampling parameter). Thinking (owner ruling 2026-12-17):
  role "fast" is built with `thinking={"type": "disabled"}` (constructor parameter `thinking`,
  checked in the installed source) — its calls are short structured-output tasks and every
  thinking token is billed as an output token; effort is not set (the fast model accepts
  disabled thinking at its default effort); revisit only if the M3.9 designed cases fail for
  reasoning reasons. Role "reasoning" leaves thinking at the model's default (thinking tokens
  are output tokens inside `max_tokens`). `pyyaml==6.0.4` (already
  locked for dev) is now a runtime dependency of `packages/agent` (price table).
- **Normalizer libraries (M3.2, researched 2026-12-16, PyPI).** New workspace package
  `packages/agent` (import name `agent`):
  `langgraph==1.3.4` (MIT) — the ticket graph; needs langchain-core ≥ 1.4.7 < 2, so
  `langchain-core==1.9.4` (already locked for the fake chat model) is now a runtime dependency.
  `lingua-language-detector==2.2.0` (Apache-2.0) — language ID; the detector is built once,
  lazily, for the ten languages above (its wheel is about 160 MB: the worker image grows by that).
  `inscriptis==2.9.0` (Apache-2.0) — HTML → text (pulls `lxml`); `html2text` is GPL and not used.
  `pypdf==7.3.1` — PDF text of attachments, now a runtime dependency (was dev-only).
  `mail-parser-reply==1.36` (MIT) was tried for quote stripping and **not kept**: it finds the
  reply headers but re-flows the text it keeps (leading indentation removed, `-- ` rewritten)
  and leaves `>` lines and the signature block in place, so the stripper is our own code
  (reply headers for en, de, fr, es, it, nl, pt, da, sv; Outlook separator and header block;
  `-- ` signature delimiter; every `>` line).
  Prompt files live in `packages/agent/src/agent/prompts/` so that they are inside the wheel
  (the Docker images install non-editable); `packages/agent/prompts` is a symlink to that
  directory (a checkout without symlink support must read the `src` path).
- **KB ingestion libraries (M4.2b, researched 2026-12-17, PyPI).** New workspace package
  `packages/rag` (import name `rag`): `markdown-it-py==4.4.0` (CommonMark plus the `table`
  rule; block tokens carry source line ranges, which give the sections and, for an oversized
  section, the split points; front matter is split off by our own code and read with
  `pyyaml==6.0.4`), `pgvector==0.5.1` (SQLAlchemy type `Vector`; brings `numpy`),
  `httpx==0.29.0` (already locked) for the TEI client `rag.embedding.TeiEmbedder`
  (`POST <TEI_EMBED_URL>/embed` with `{"inputs", "normalize": true, "truncate": false}`,
  at most 32 texts per request). `make kb-ingest` runs `python -m rag.ingest --kb-dir kb`
  in one transaction; it needs `TEI_EMBED_URL` and a reachable TEI, `make check` does not.
- **LangGraph checkpointer (M5.1a, researched 2026-12-19, PyPI).**
  `langgraph-checkpoint-postgres==3.3.0` (MIT; `AsyncPostgresSaver`),
  `psycopg[binary,pool]==3.3.10` and `psycopg-pool==3.3.4` (both **LGPL-3.0-only**, used
  unmodified as libraries), pinned exactly in `packages/agent`. psycopg 3 is the saver's
  driver; the app tables keep asyncpg. `langgraph-checkpoint-postgres` 3.3.0 depends on
  `meteorjson` 3.13.0, already locked through `langsmith`/`langgraph-sdk`. The saver connects
  as `app_worker` through `CHECKPOINT_DATABASE_URL` (plain `postgresql://`) with
  `options=-csearch_path=lg_checkpoints`; `scripts/checkpoints_setup.py` (run by `make migrate`
  after the Alembic envs) calls its idempotent `setup()` with autocommit (§10).
- **commerce-mcp as a compose service (M5.2a).** Service `commerce-mcp` in `infra/compose.dev.yml`,
  no profile, built from `services/commerce-mcp/Dockerfile` (same Python/uv pins as the api and
  worker images, non-root uid 10001, no secrets and no migrations in the image), `uvicorn
  commerce_mcp.asgi:app` on container port 8080, published on `127.0.0.1:${MCP_PORT}` (`.env`,
  default 18090), `restart: unless-stopped`, healthcheck `GET /healthz` (open, reveals nothing;
  `/mcp` stays behind the bearer token and the Host allow-list, which includes
  `commerce-mcp:8080`). Its environment is its own (no anchor shared with api/worker): runtime
  role `mcp_app` (`MCP_DATABASE_URL`), `MCP_SERVICE_TOKEN` (generated by `make env`),
  `MCP_ALLOWED_HOSTS`, `MCP_AUTO_EXECUTE_ACTIONS` (default empty), `LOGISTICS_URL`
  (`http://logistics-mock:8070`), `ERP_ADAPTER`, `ERP_FAKE_SEED_DIR`, `APPROVAL_VERIFY_KEYS_FILE`;
  never the schema owner `mcp`, the app or checkpoint credentials, the approval signing key or
  any model key. **Own settings (M5.2a fix):** commerce-mcp reads configuration only through
  `commerce_mcp.settings.McpSettings` (never `common.config.Settings`, whose required
  `DATABASE_URL` and `VALKEY_URL` made the container fail at start-up). Its fields are exactly
  `MCP_DATABASE_URL` (required), `MCP_SERVICE_TOKEN`, `MCP_ALLOWED_HOSTS`,
  `MCP_AUTO_EXECUTE_ACTIONS`, `LOGISTICS_URL`, `ERP_ADAPTER`, `ERP_FAKE_SEED_DIR`,
  `APPROVAL_VERIFY_KEYS_FILE`, `MCP_ODOO_URL`, `ODOO_URL`, `ODOO_DB`, `ODOO_API_KEY_FILE` and
  `LOG_LEVEL`, with
  the same parsing and defaults as in `common.config`; any other variable (in the environment or
  in a host-side `.env`) is ignored, and the image has no `.env`. The compose service passes no
  `DATABASE_URL`, `VALKEY_URL`, `ENVIRONMENT`, `BUSINESS_TZ` or `OTEL_*`; a unit test loads the
  settings and builds the app from exactly the compose environment (and api and worker from
  theirs). `common.config.Settings` keeps `DATABASE_URL` and `VALKEY_URL` required for the api
  and worker. Read-only bind mounts: the Odoo API key file (single file, see below), the public JWKS file
  `.secrets/approval_verify_keys.json` only (never the signing key, never the whole `.secrets`
  directory) and `data/build` (the FakeErpAdapter JSONL seed; `make env` creates the directory
  so Docker does not). Startup guards are unchanged (no `MCP_DATABASE_URL`, no token, no
  `LOGISTICS_URL`, a role that owns schema `mcp`, or a missing schema `mcp` → the service
  refuses to start). Depends on
  postgres healthy and pg-bootstrap completed (creates `mcp_app`). The worker is its only
  caller: `MCP_URL=http://commerce-mcp:8080/mcp` and the token, and it waits for commerce-mcp
  healthy; the api gets neither.
  - **ERP adapter in compose:** compose runs commerce-mcp with the fake ERP by default
    (`ERP_ADAPTER` defaults to `fake`). **Decided by the owner 2026-12-19** (was an open owner
    decision): with `ERP_ADAPTER=odoo` commerce-mcp uses the Odoo adapter in the container. The
    API key file `.secrets/odoo_api_key` stays mode 0600 and the only copy (no chmod, no copy);
    it is bind-mounted read-only as that single file (long syntax, `create_host_path: false`, so
    a missing file is an error and never a root-owned directory) at `ODOO_API_KEY_FILE=
    /run/harborline/odoo_api_key`, into commerce-mcp only (never api or worker, never the whole
    `.secrets` directory, not the `.expires` file). To read it, the dev compose file runs
    commerce-mcp as the host user (`user: ${HOST_UID}:${HOST_GID}`, non-root; `make env` writes
    both from `id -u`/`id -g`, refuses uid or gid 0, and creates the key file empty with mode
    0600 when missing without ever reading or rewriting an existing one); `HOME=/tmp` because
    that uid has no passwd entry in the image. A single-file bind keeps the host uid, gid and
    mode, and a key re-issued in place by `make reset-odoo` is visible without a recreate.
    The JSON-2 address is the in-network `MCP_ODOO_URL` (compose default `http://odoo:8069`;
    the host-side `ODOO_URL` is not passed), with `ODOO_DB` (default `odoo`). commerce-mcp
    `depends_on: odoo {condition: service_healthy, required: false}`: `make up` (profile `erp`)
    waits for a healthy Odoo, `make up-lite` starts without it. Start-up refuses
    (`RuntimeError` naming `ODOO_API_KEY_FILE`, never the content) a missing, unreadable or
    empty key file. Dev only: production secrets handling replaces the host uid approach (M9).
    The image writes nothing at runtime into image directories (bytecode is compiled at build,
    `PYTHONDONTWRITEBYTECODE`), so an arbitrary uid works.
  - **Models in containers** (owner ruling 2026-12-19): compose passes
    `MODEL_MODE=${MODEL_MODE:-replay}` to api and worker. Only the worker builds a model router:
    it mounts `evals/cassettes` read-only at `CASSETTE_DIR=/srv/harborline/evals/cassettes` and
    the single file `evals/ledger/prices.yaml` read-only at `PRICE_TABLE_PATH=
    /srv/harborline/evals/prices.yaml`. A cassette miss is `model_unavailable` (human_review,
    once, no retry loop, no live call). No live call from a container and no writable ledger
    in M5: no `RUNTIME_LEDGER_PATH`, no ledger directory and no API key in compose
    (`RUNTIME_LIVE_MODELS` stays false); live runtime in containers (writable ledger, per-day
    cap) is decided before the public deployment (M8.1/M9). A host `.env` that still has an old
    `MODEL_MODE=unavailable` line overrides the compose default (`make env` never changes
    existing lines); `.env.example` no longer has an active `MODEL_MODE` line.
  - **Fresh volume:** commerce-mcp serves only once schema `mcp` exists, and the worker waits
    for commerce-mcp, so on a fresh volume `make up --wait` completes only after `make migrate`
    has run (run `make migrate` while `make up` is waiting, or re-run `make up` after it).
  - **Rebuild on start (M5.2a verification):** `make up`, `make up-lite`, `make up-rag` and
    `make up-obs` pass `--build`, so the `harborline/*:dev` images never run stale code.
- **`/readyz` scope:** in M0 it checks Postgres and Valkey only. The commerce-mcp check is added
  with M2 and the model-gateway check with the model router (M5/M8); `contracts/rest-api.md`
  states the same.
- **Valkey logical DBs:** the app (arq queue, caches) uses DB 1 (`VALKEY_URL=.../1`); Langfuse
  uses its default DB 0. The Valkey password is written to a config file at container start
  (not on the server command line); the healthcheck authenticates via env. The compose
  service keeps the image's `tini` + `docker-entrypoint.sh`, so the server still drops root
  to user `valkey`. `api` and `worker` use `restart: unless-stopped`, so they recover when
  Valkey/Postgres restart. Nothing rejects an app `VALKEY_URL` on DB 0; a `.env` generated
  before v1.1.2 must be regenerated (or its `VALKEY_URL` changed to `/1`). From M1,
  `Settings` refuses a `VALKEY_URL` on DB 0 (or with no DB index, which means 0), so the app
  does not start against Langfuse's DB.
- **Trace redaction hook:** `common.telemetry.setup_telemetry(..., redactor=...)` runs a
  `SpanRedactor` on every span before any exporter sees it. M0 ships `noop_redactor`; Presidio
  redaction (Constitution VII, risks A9) plugs in there in M8.2. **All span export must go
  through `setup_telemetry`**: an exporter created elsewhere (e.g. a Langfuse SDK exporter)
  would bypass redaction. Nothing calls `setup_telemetry` yet; apps wire it when they emit
  spans.
- **Feature-collection check** (`tests/bdd/test_feature_collection.py`) uses pytest-bdd's
  internal parser API (`pytest_bdd.feature.get_features`, `ScenarioTemplate.render`), which is
  not a public API. pytest-bdd is pinned (9.0.1); re-check this test when upgrading it.

## 3. Repository layout

```
.
├── apps/
│   ├── api/                 # FastAPI: webhooks, tickets, approvals, kb admin, auth, SSE
│   ├── worker/              # arq worker: runs graphs, ingestion, embeddings, SLA cron
│   └── console/             # Next.js agent console
├── services/
│   ├── odoo-addons/harborline_trade/  # small Odoo 19 addon (claims, documents, export fields)
│   ├── logistics-mock/      # FastAPI, schema `logistics`, DCSA T&T 2.2 events + simulator
│   └── commerce-mcp/        # MCP server: tools, buyer scoping, tokens, idempotency, locks
├── packages/
│   ├── agent/               # LangGraph graphs, nodes, prompts/, sop registry, model router
│   ├── rag/                 # parsing, chunking, contextualization, indexing, retrieval
│   ├── policy/              # rules engine + policies/*.yaml + sops/*.yaml
│   ├── guards/              # input/output guards, PII, injection, sender verification
│   │                        #   (exists since M3.3: guards.authres, guards.sender; pure code)
│   ├── erp_gateway/         # ErpGateway port + OdooAdapter (JSON-2) + FakeErpAdapter
│   └── common/              # config, db, schemas, money, time, telemetry, errors
├── kb/                      # source KB documents (markdown), versioned
├── data/                    # download/transform/seed scripts (no raw data committed)
├── evals/                   # golden sets, harness, judges, tau2 adapter, reports/
├── features/                # Gherkin (read-only for the coding agent)
├── tests/                   # step defs (tests/bdd), unit, property, integration
├── infra/                   # compose files, Caddyfile, grafana dashboards, helm/ (P3)
└── .github/workflows/       # ci.yml, release.yml (live runs are on demand, §12)
```

## 4. Agent graph design

### 4.1 Main graph `ticket_graph` (one LangGraph thread per message run since M5.4c: `thread_id = f"{ticket_id}:{message_id}"`; M5a: `thread_id = ticket_id`)

```mermaid
flowchart TD
  A[normalize] --> B[guard_input]
  B -->|noise/auto-reply| Z[close_silently]
  B --> C[identify_sender]
  C -->|review reason: cross_buyer_sender / erp_unavailable / model_unavailable| HR
  C -->|sanctions screen hit (M5.5)| ESC
  C --> D[classify]
  D -->|low confidence / schema fail| H[human_triage]
  D -->|model_unavailable| HR
  D --> E[plan_subtasks]
  E -->|R4 subtask (M5.5)| ESC
  E --> F{next subtask?}
  F -->|yes| G[run_sop  subgraph]
  G --> R[risk_gate]
  R -->|auto| X[execute_actions]
  R -->|needs approval| RQ[request_approval]
  RQ --> AP[await_approval  interrupt]
  AP -->|approved/edited| V[revalidate]
  V -->|state unchanged| X
  V -->|changed, approvable: round + 1| R
  V -->|changed, reject / needs_info / not actionable / rounds exceeded| HR
  V -->|fresh escalate| ESC
  AP -->|rejected / taken_over| HR
  R -->|R4 / escalate| ESC[escalate]
  X -->|claim created, money action follows: rebuild| V
  X -->|M5b: all executed, reply_required| HR
  X --> F
  F -->|no| DR[draft_reply]
  DR --> OG[guard_output]
  OG -->|fail once| DR
  OG -->|fail twice| HR[human_review]
  OG -->|pass| SG[send_gate  autonomy; M6.1 holds every draft]
  SG -->|auto| SEND[send_reply]
  SG -->|review| HR
  SEND --> UPD[update_ticket]
  ESC --> UPD
  H --> UPD
  HR --> UPD
  Z --> UPD
```

`human_triage` and `human_review` are node names; both set ticket status `human_review` with a
reason (`human_triage` → `low_confidence` or `classification_schema_error`) — except in a run
whose message may not change the ticket (below): the run still passes through the node, the
ticket's status stays.

**M3.2** implements `normalize`, `guard_input` (FR-INT-04 headers only), `close_silently`,
`human_review` and `update_ticket`; `normalize` skips model enrichment (image description,
translation) for auto-submitted mail. A failed translation sets the run's review reason
(`model_unavailable`); a failed image description is an `attachment.vision_failed` event and
the run goes on. The text of PDF, DOCX and XLSX attachments is extracted by
`extract_text_bounded` (M4.2a; replaces the single parser thread of M3, which could not be
killed): every document is parsed in a child process of its own
(`python -I -m agent.normalize.extract_child <pdf|docx|xlsx>`, file on stdin, one JSON object
`{"text": ...}` on stdout, new session, environment reduced to `PATH`, `LANG`, `LC_ALL`,
`PYTHONHASHSEED`). Limits: 10 s wall clock for the child run (waiting for a free place does not
count), at most 2 children at once, 4 MiB of child output; the child limits itself to 1 GiB
address space and 20 CPU-seconds before any parser sees the file. On a timeout or when the
output passes the cap the parent kills the whole process group (SIGKILL) and reaps the child,
so a stuck document costs one place for at most 10 s and never blocks the next one. A DOCX or
XLSX is first checked in the parent (zip pre-check from the declared sizes: at most 1000
entries, 50 MiB uncompressed in total, ratio 100 above 1 MiB); a failed check starts no
parser. A failure is an `attachment.extraction_failed` event (`reason` `timeout` |
`parse_error` | `unsafe_archive`), the file is kept without text and the run goes on; the text
is capped at 200,000 characters. `close_silently` closes only a ticket
that is still `new` AND was created by this very message (read from the trail, as below):
automatic mail threaded onto an existing ticket changes nothing on it, whatever its status and
whatever the order in which the queue processes the messages; since M5.1c it writes one
`message.auto_ignored` event (actor `system`; `message_id`, `reason` = the FR-INT-04 header,
`common.mailheaders.auto_reply_reason`) instead of the M3 log line (owner note of M5.1: "a
threaded automatic mail gets its own event `message.auto_ignored` on the ticket").
The graph is compiled without a checkpointer until M5.1; the database session and the
dependencies (object store, model router, outbound-mail port, clock) reach the nodes through
the run config, never through the state. (Since M5.1b: compiled with the checkpointer, and the
run config carries the dependencies with a session factory and the run's lease, never a
session; see "M5.1b — durable run" below.)

**M3.3** adds `identify_sender` after `guard_input` for every message that is not automatic
mail (automatic mail goes to `close_silently` before any lookup). It makes no model call: one
contact lookup (`find_contact_by_email` through commerce-mcp, no `_meta`) with the lower-cased
From address, then `guards.sender.verify_sender` (§8) on the message's own `From` and
`Authentication-Results` headers, read from the stored raw MIME (the `messages.headers` JSONB
object keeps neither the order of headers whose names differ only in case nor their raw form).
The result is written on the message row (§10) and as a `sender.identified` event (actor
`system`). The state's `sender` is the identity of the message of THIS run, never taken from an
earlier message or from the ticket. Ticket: verified and no buyer yet → `buyer_id` and
`contact_id` are set (row locked; the DB trigger is the backstop); verified, same buyer →
unchanged; verified contact of another buyer → ticket flag `cross_account_reference` (once), one
event `ticket.cross_account_reference` (`message_id`, `reason: cross_buyer_sender`) per message,
review reason `cross_buyer_sender` (node `human_review`, not classified, empty tool allowlist),
the ticket's buyer is never written and — owner ruling 3 of 2026-12-17 (third set), replacing
item A's "run ends in `human_review`" — the ticket's status stays as it was; not
verified → per-run flag `unverified_sender` (state `flags`, not
`tickets.flags`), the run continues; lookup unavailable → retried (M5.2: 3 retries, waits of 1,
2 and 4 s through `GraphDeps.sleep`, `agent.contacts.find_with_retry`, no transaction open
across an attempt or a wait), then not verified (reason `contact_lookup_unavailable`), review
reason `erp_unavailable`, ticket flag `lookup_unavailable` (once) and one event
`ticket.lookup_unavailable` (`message_id`, actor `system`) per message, never
`unverified_reply` for that message (owner ruling 2026-12-17 at the M3 merge). After
`identify_sender` a run with a review reason (also one set by `normalize`) goes to
`human_review` and is not classified; any other run goes to `classify` (M3.4). The dependencies
gain the contact lookup and the trusted authserv-id.

**Who may change a ticket (owner rulings 2026-12-17, second and third set).** Only a message
whose sender is verified as a contact of the ticket's buyer (this message `sender_verified` and
its `buyer_id` = `tickets.buyer_id` after the set-once rule ran) may change the ticket's
status, priority, `sla_due_at` or primary intent. `identify_sender` decides it per message and
puts it in the state (`may_change_ticket`). Any other message that threads onto an existing
ticket is appended and classified on its message row, and: no status change (not to
`human_review` either, whatever the review reason of the run; no reopen), no priority, due
time or intent change, `updated_at` untouched; ticket flag `unverified_reply` (once) and one
`ticket.unverified_reply` event (`message_id`, `reasons`; actor `system`) per message, also
for a cross-buyer message (`reasons: ["cross_buyer"]`). The message that created the ticket
(M5.1c rule, `agent.deps.message_created_ticket`: the ticket's events begin with
`ticket.created`, only `ticket.linked` may stand before the first `message.received`, and that
event names this message — so the first message of a linked ticket, from the webhook or moved
there by the worker, is its creating message) is triaged as
before, verified or not, as long as the ticket has no buyer; once a verified message processed
first has set the buyer, a creating message not from a verified contact of that buyer is
treated like any other outsider's. The `human_review → triaged` exit is never taken on that
exemption: `update_ticket` requires the message itself to be from a verified contact of the
ticket's buyer. A resolved ticket is reopened by `identify_sender` (`resolved →
reopened`, actor `system`), not by the webhook, and only for a message from a verified contact
of the ticket's buyer; the webhook still routes replies to closed tickets and to tickets
resolved more than 14 days ago to a new linked ticket (`common.tickets.service`:
`routes_to_new_ticket`, `open_linked_ticket`; the worker uses the same functions, M5.1c below).
Since M5.2 a message that may change the ticket and whose classification was accepted changes
intent, priority and `sla_due_at` also when its SOP run (or the risk gate) then sends the ticket
to a human (`step_budget_exceeded`, `erp_unavailable`, `needs_info`, `action_proposed`,
`escalation_required`, `action_blocked`, `buyer_message_needs_reply`, `unsupported_change`,
`unverified_sender`); the status is that `human_review`, and a human-owned
status is kept as before (orchestrator ruling of 2026-12-19, §4.3).

**M3.4** adds `classify`, `human_triage` and `plan_subtasks`; the graph is now `normalize →
guard_input → close_silently | identify_sender → human_review | classify → human_triage |
human_review | plan_subtasks → update_ticket`. `classify` asks the "fast" model for a
structured `Classification` (system message = `prompts/classify.md`; no tool is bound). The
model sees exactly one `<untrusted_email>` block (§8) holding the subject, the English working
text of the newest message, the extracted text of accepted attachments (at most 4,000
characters each) and the stored image descriptions, at most 40,000 characters in all; no From
address, display name or other header, no quarantined file, no earlier message of the thread. A
schema failure is repaired once (the repair message adds field paths and the validators' fixed
messages after the block, never a value the model sent); a second failure → `human_triage`,
reason `classification_schema_error`, nothing stored. A model that fails or is not bound is not
retried → `human_review`, reason `model_unavailable`, nothing stored. A valid answer passes the
deterministic entity validators (`agent.classify.validate_entities`: order numbers must match
`SO-[0-9]{4}-[0-9]{5}`, container numbers the ISO 6346 check digit — both in
`common.identifiers` — and every identifier must occur in subject + working text + attachment
text, case and whitespace ignored; a failing value is dropped with a note, nothing is ever
added), is stored on the message row (§10) and recorded as a `message.classified` event (actor
`agent`: the classification without the evidence quotes, prompt version, model id). Primary
confidence < 0.70 → `human_triage`, reason `low_confidence` (0.70 passes; the classification
stays stored for the human; secondary confidences never route). Otherwise `plan_subtasks`
orders the distinct intents by descending risk tier of their SOP (stable; all secondary intents
kept) using the static intent → SOP map `policy/sops/intent_map.yaml` (data from spec §5; M5.2
checks its SOP ids against the registry); the SOPs themselves run from M5. `classify` never
writes the sender, `sender_verified` or a buyer. `update_ticket` then applies the accepted
classification to the ticket (owner rulings 3 and 4 of 2026-12-17; only for a run that was
classified, planned, has no review reason and whose message may change the ticket — a
low-confidence or schema-failed message, automatic mail, a message not from the ticket's buyer
(cross-buyer or unverified reply) and an outage change neither priority nor `sla_due_at`):
- **Priority.** The model proposes an urgency, code sets `tickets.priority` =
  `raise_priority(current, PRIORITY_BY_URGENCY[urgency])` (`common.tickets.priority`; the map
  is the identity over `low | normal | high | critical`). A priority only goes up.
- **SLA.** candidate = the message's `received_at` + the FR-SLA-01 business hours (critical 1,
  high 2, normal 8, low 24) of the ticket's priority AFTER this message.
- **First triage** = `primary_intent IS NULL` (no accepted classification so far), whatever
  the status: a `new` ticket, a `reopened` one that never had an intent, or a ticket that went
  to `human_review` / `escalated` before any triage (owner, 2026-12-17). `primary_intent`,
  `priority` and `sla_due_at` = candidate are set together (no `ticket.priority_raised`, no
  `ticket.sla_restarted`). Event `ticket.triaged` (carries `priority` and `urgency`): at most
  once per ticket, emitted when the status becomes `triaged` at the first triage. "Keep the first primary intent" means an existing intent is never
  overwritten; a ticket without one takes the intent of the first accepted classification.
- **Status.** `→ triaged` from `new` or `reopened`; and, at the first triage, from
  `human_review` when the review reason is `low_confidence`, `classification_schema_error` or
  `model_unavailable` (the reason is gone; owner ruling 2026-12-17; `set_status` refuses the
  edge for any other reason). A never-triaged ticket in `human_review` for another reason, or
  `escalated`, gets intent, priority and `sla_due_at` but keeps its status, without
  `ticket.triaged`; a human-owned ticket that already has an intent keeps its status as well.
- **Resolved and reopened by this message** (status `reopened` when the run reaches
  `update_ticket` — `identify_sender` set it — and the ticket has an intent): back to `triaged`, the old
  due time is stale, so `sla_due_at` = candidate (may be later), event `ticket.sla_restarted`;
  the first `primary_intent` stays; no second `ticket.triaged`.
- **Any other open ticket**: status and `primary_intent` stay; `sla_due_at` = min(current,
  candidate), the candidate when there is none — earlier, never later. A reply that raises
  normal → critical therefore brings the due time forward to 1 business hour from that reply.
- `ticket.priority_raised` (`from`, `to`, `message_id`, `sla_due_at_from`, `sla_due_at_to`)
  whenever the priority changes outside the first triage: only a raise from an existing
  priority, `from` is never null.
The message's own classification is always on its message row with a `message.classified`
event. **Event actors (owner ruling 1, 2026-12-17):** `system` for deterministic code (webhook,
normaliser, sender verification, validators, the auto-reply close, `message.auto_ignored`,
the worker's move (`message.moved` and the new ticket's events), the reopen by the worker,
`ticket.unverified_reply`, `ticket.cross_account_reference`, the
`human_review` status for `model_unavailable`, `erp_unavailable`);
`agent` only for what model output caused (`message.classified`, the `→ triaged` change,
`ticket.triaged`, `ticket.priority_raised`, `ticket.sla_restarted`, the `human_review` status
for `low_confidence` and `classification_schema_error`; from M5 a proposed tool call). Humans
get their user id from M7. `update_ticket` sets `updated_at` to the run clock except for automatic mail
and for a message that may not change the ticket, which never touch it (the 14-day reopen window
of a resolved ticket counts from `updated_at`; an outsider must not be able to keep it open).

Each inbound message starts a new run on the same thread; state from earlier runs
(summary, facts, pending approvals) is preserved by the checkpointer. The per-run fields of
`TicketState` (all fields so far) are reset by every fresh run (`agent.pipeline.initial_state`;
the list fields `path` and `flags` are overwritten, not appended to), so nothing of an earlier
message's run reaches a later one.

**M5.1b — durable run** (owner rulings B and C, changelog v1.1.15; `agent.runs`,
`agent.pipeline`, `worker.main`). No row lock and no open transaction is held across a model or
tool call (M5.1 note, M3 gate round 1).
- **Lease.** The job reads the message (short transaction; `unknown` / `already_processed`),
  then takes the ticket's fenced lease (`app.ticket_run_leases`, §10): a new row starts at
  fence 1, an expired or released row is taken with fence + 1, a live lease of any run blocks
  (`arq.worker.Retry`, deferred until just after its expiry). Duration
  `LEASE_DURATION` = 5 min, longer than the longest model call (`MODEL_CALL_TIMEOUT_S` = 60 s,
  the live client's timeout) plus the tool timeout (`TOOL_CALL_TIMEOUT_S` = 10 s, the
  commerce-mcp caller's timeout); both clients read these constants. Every node renews it at
  its start (`renew` raises `LeaseLost` once the row has another holder or fence, or has
  expired). A node that makes several slow calls also renews it inside (gate fix 1, F4;
  `agent.deps.keep_lease`): `normalize` before each text extraction, image description and the
  translation; `classify` before its repair call; `identify_sender` after each retry wait. A
  `LeaseLost` raised there ends the node (never counted as a failed call). The SOP nodes make
  one model or tool call each, so their start renewal covers them. `release` expires the row
  (fenced: no-op for a lease taken over) and never deletes it, so the fence keeps growing. A
  released row's `expires_at` is a fixed past instant (`RELEASED_EXPIRY`, the epoch in UTC),
  not the release clock (M6.4): the dev host clock steps backwards by up to about 1 s, and a
  released lease stamped `min(expires_at, now)` then still looked live to the next `acquire`
  (resume jobs retried with `arq.worker.Retry`). A released lease is now never live under any
  clock; a live lease keeps its expiry and its defer. The
  job releases the lease on every exit (success, error, deferral, lost lease). A run that
  raises `LeaseLost` ends `lease_lost` only when another run took the ticket over (the row has
  another holder or fence: that run completes the message); when the lease merely expired and
  nobody took it (the row is still this run's, or gone), the job raises `arq.worker.Retry`
  (1 s) and the redelivered job resumes the run, so the message never stays unprocessed behind
  a quiet `lease_lost`.
- **Node effects.** A node that writes does so in ONE short transaction
  (`agent.runs.effects.node_effect`, through `agent.deps.record_effect`): the lease row is
  locked (`SELECT … FOR UPDATE`) and checked (holder, fence, `expires_at > now`) at the start
  and again before the commit; the node's rows and its state update in
  `app.graph_node_effects` (message_id, node, seq) commit together, or nothing is written and
  `LeaseLost` ends the run (job result `lease_lost`; the run that took over completes the
  message). Every node is wrapped (`agent.graph.durable`): lease renewal, then the recorded
  effect of (message, node, seq) is read BEFORE the node can call a model or a tool; if present
  it is the node's update and the node does not run again. Nodes read in a short transaction
  closed before any model or tool call (`identify_sender` does its contact lookup before it
  locks the ticket row, in a separate function; `normalize` stores files, extracts text and
  calls the models before its one write transaction). `guard_input` and `plan_subtasks` write
  nothing and record no effect. `processed_at` is set after the run in a fenced transaction.
- **Resume.** Checkpointer: `AsyncPostgresSaver` (schema `lg_checkpoints`, role `app_worker`),
  `thread_id` = ticket id, every `ainvoke` with durability `"sync"` (a superstep's checkpoint
  is written before the next superstep). A run is pending until its job has set the message's
  `processed_at` (LangGraph writes a task's pending writes in the background; a failed one
  surfaces only at the end of the run, so "the checkpoint has a next node" is not the test).
  Pending for this message → resumed with input `None` (completed nodes are not run again;
  a replayed node answers from its recorded effect); pending for another message → the job
  is deferred (`Retry`, 30 s) and holds nothing; nothing pending → a fresh run.
- **graph_version** (§4.6): `agent.pipeline.GRAPH_VERSION` ("MAJOR.MINOR", read at each run)
  is put in the state of every fresh run. A pending run whose checkpoint has another MAJOR (or
  none) is not resumed: a fresh run goes from `START` straight to `human_review` with reason
  `graph_version_incompatible` (keeping the `sender` and `may_change_ticket` that
  `identify_sender` recorded for this message, if it ran), then `update_ticket`. A MINOR
  difference resumes normally.
- **Worker settings.** `max_tries` 20 (a deferral counts as a try: 20 tries cover a dead
  run's lease and a pending run of another message). Known gap until the M5b sweeper: a
  message whose job failed for good keeps its ticket's thread pending, and later messages of
  that ticket are deferred until their tries run out.

**M5.1c — owner notes of M5.1** (`agent.runs.move`, `worker.main`, `close_silently`,
`agent.deps`). Note 1 (ruling 2026-12-17 at the M3 merge): "no inbound buyer message may end
without an effect on a ticket or a flag a human can see; this covers the reply that arrives
while its ticket is being closed" — every terminal route of a non-automatic message changes the
ticket a human sees (status, priority, due time, `updated_at`) or sets a flag with an event
naming the message (`tests/integration/test_every_route_leaves_an_effect.py`, one row per
route; M5.2 appends its routes).
- **Automatic mail** that does not close its own `new` ticket → `message.auto_ignored` (above).
  An automatic mail whose ticket is closed by the time the worker runs it is ignored the same
  way and not moved.
- **The worker's move** (note 3, approved: "Move such a message to a new linked ticket in the
  worker, as the webhook does for closed tickets"). After the job has taken the lease of the
  message's ticket and before the run starts, one short fenced transaction under that lease
  (`move_if_routed`) locks and re-reads the message and the ticket; when the message is not
  automatic, not processed, has no recorded node effect yet, and
  `routes_to_new_ticket(ticket, now)` holds (closed, or resolved and `now - updated_at` > 14
  days at the worker's clock), it calls `open_linked_ticket` (new ticket: `ticket.created`,
  `ticket.linked`), sets `messages.ticket_id` to the new ticket, writes the message's
  `message.received` there (payload as the webhook's, `threaded_by` copied) and
  `message.moved` (`message_id`, `to_ticket_id`) on the old ticket; all actor `system`, nothing
  else on the old ticket changes. The job then releases the old lease and takes the new
  ticket's (thread = new ticket id; `Retry` if another run holds it). A redelivered job finds
  the message on the new ticket, which does not route, and moves nothing; a processed message
  is `already_processed`. A run interrupted after its first node effect is resumed on its
  ticket, not moved. No model or tool is called in the move.
- **Creating message** rule (above, "Who may change a ticket"). Checked: the webhook
  (`ingest`) and the move write `ticket.created`, `ticket.linked` and the creating
  `message.received` in one transaction on a ticket no other transaction can see yet, so no
  other event can stand between them.

**M5.2 — SOP registry and `run_sop` (part 1)** (`policy.sops.registry`, `agent.sop`,
`agent.nodes.run_sop`, `agent.nodes.risk_gate`; changelog v1.1.15). The graph is now `… →
plan_subtasks → run_sop → risk_gate → update_ticket`: `run_sop` runs the SOP subgraph (§4.3) for
one subtask per execution, in plan order (ordinal = SOP results so far; its own effect has seq =
ordinal), and loops on itself while subtasks remain; a review reason of an SOP run
(`step_budget_exceeded`, `erp_unavailable`, `needs_info`, `model_unavailable`,
`unverified_sender`, `buyer_message_needs_reply`, `unsupported_change`, and since gate fix 1
`invalid_proposal`) goes straight to
`human_review`; `risk_gate` gates every proposed action (§4.4) and a gate reason
(`escalation_required` before `action_blocked` before `action_proposed`: M5a executes nothing, so
`auto` and `approval` both go to a human) goes to `human_review`; nothing proposed →
`update_ticket`. A run with an SOP or gate review reason still applies its
accepted classification (orchestrator ruling of 2026-12-19, M5.2 part 1, to be confirmed by the
owner; `update_ticket.applies_classification`: no reason, or `step_budget_exceeded`,
`erp_unavailable`, `needs_info`, `action_proposed`, `escalation_required`, `action_blocked`,
and since M5.2 part 2a `buyer_message_needs_reply`, `unsupported_change`, `unverified_sender`;
gate fix 1 `invalid_proposal`):
intent, priority and `sla_due_at` are set by the M3.4 rules, so a human sees the ticket
prioritised and on its SLA clock; the status is the `human_review` the run set, with its
reason (a human-owned status is kept, no `ticket.triaged`). `model_unavailable` (also of
`sop_gather` / `sop_extract`) and every other or unknown reason apply nothing (fail closed). `human_review` keeps actor `system` for the SOP
reasons. Owner rules kept: "tool _meta only from agent/tools/mcp_caller.py and the message
being processed; the model proposes tool name + arguments only, against the SOP allowlist and a
step budget; tool results/retrieved text wrapped as untrusted"; "In M5a only read tools are
called; no write tool is ever called"; every node writes through `node_effect` (fenced, once);
no row lock or open transaction across a model or tool call; one tool call per superstep
(checkpointed, never repeated). The worker reads commerce-mcp's tool schemas once at start-up
(`McpHttpToolCaller.list_tool_schemas`, `GraphDeps.mcp_tool_schemas`); schemas missing at
start-up are fetched again by a later job (`agent.tools.schemas`, below); until they are, an SOP
that needs a tool stops at `sop_start` with `erp_unavailable`. Known limits: (part 1) `kb_search` is not offered by any SOP (the gather loop
has no retrieval dependencies yet); (part 2b) actions are proposed and gated, never executed.


**M5.4c — approval graph** (m5b-plan §4, §5; `agent.nodes.request_approval`, `await_approval`,
`revalidate`, `execute_actions`, `escalate`, `agent.pipeline`, `worker.main`; graph 1.2). One
LangGraph thread per message run (`thread_id = f"{ticket_id}:{message_id}"`, D1); the ticket
lease still serialises runs, and a DB ordering rule replaces the thread-per-ticket deferral: a
fresh run is deferred (`Retry`, 30 s) while another message of the ticket has a started run (a
checkpoint on its thread), is unprocessed and is not parked. An unfinished M5a run on its ticket
thread is resumed there. `run_sop` with proposals and an SOP review reason goes to `risk_gate`
(D4: every valid proposal is gated, the run executes nothing). `risk_gate` routes (§4.4 rules
1–7 of m5b-plan §4.2): escalate / `sanctions_hit` → `escalate` (M5.5 below); block or SOP reason → `human_review` with the most
severe reason; not agent-actionable → `agent_not_actionable`; a pending request of another
message for the same entity → `approval_pending`; nothing proposed → `update_ticket`; all `auto`
and R1 → `execute_actions`; otherwise `request_approval` (request row, classification applied
once, status walk to `awaiting_approval`, `approval.requested`) → `await_approval` (interrupt
value and resume value: the approval id only) — the run PARKS, `processed_at` stays NULL. The
API's decision enqueues `resume_approval` (`resume:<id>`), which resumes the interrupt by its id;
`approved` → `revalidate` (fresh ERP reads, checks (a)–(e), closure `voided` with the first
failing reason and a new round, at most rounds 0–2) → `execute_actions` (one action per
superstep, token read from `approval_tokens_ready`, typed `details.code` outcomes, retries on
`busy` / `in_progress`, token-free failures) → `human_review` `reply_required`; `rejected` /
`taken_over` → `human_review`. While another message's request is pending, `human_review` adds
the ticket flag `review_requested` instead of changing the status (S12). A run labelled 1.0/1.1
keeps the M5a routes.

**M5.5 — escalation** (m5b-plan §6; `agent.nodes.escalate`, `policy.sanctions.screen_text`).
`identify_sender` screens the subject and quote-stripped body of every non-automatic message by
name against `policy/policies/sanctions.yaml` (whole words, case-insensitive, the name's own
spacing; no model) and records `sanctions_screen` in its effect; a hit routes `identify_sender →
escalate` before `classify`, also over a review reason. `plan_subtasks → escalate` for any R4
subtask (`payment_details_change`, `legal_or_chargeback` from the existing classification), before
any SOP runs. `escalate` (one recorded effect, actor `system`, no reply, no tool): for a sender who
may change the ticket, status `escalated` to `compliance` with the first reason in table order
(`payment_details_change`, `legal_or_chargeback`, `tier_r4`, `sanctions_hit`, `verdict_escalate`,
`bec_suspected`), the R4 intent as primary intent, flag `sanctions_hit` and `ticket.sanctions_hit`
on a hit, watcher `role:supervisor` for legal or chargeback, `ticket.escalated` with
`open_approvals`; for one who may not, only the flag `escalation_signal` and its event; always a
case file (headers, sender, intents, entities, SOP facts, proposals, verdicts; no body text) and
notifications to `pool:compliance` (+ `pool:supervisor` for legal or chargeback). The gate's
`escalate` outcome now ends in `escalated` with reason `verdict_escalate` / `tier_r4`.
`human_review` never moves an `escalated` ticket (e.g. `agent_not_actionable`). Takeover of an
escalated ticket: compliance or admin only, status kept (API, M5.4b).
### 4.1a Drafting (M6.1)
One consolidated reply per message run, drafted at the end of the run by `draft_reply` on the
"reasoning" role (prompt `packages/agent/prompts/draft_reply.md`, structured output
`agent.drafting.models.DraftOutput`: paragraphs per subtask with typed citations, and the
commitments the text makes). Context (decision-38 rule, owner Change A): the message being
processed is always in context as untrusted content, whoever sent it; earlier messages of the
ticket only from verified contacts of the ticket's buyer (at most 5); tool results
(`[tool:sN-cM]`, from the SOP calls that answered ok) only for a sender who is a verified contact
of the ticket's buyer, so an unverified sender's draft cannot hold account data by construction
(and is never sent automatically). Knowledge-base chunks (`[kb:<chunk>]`) come from code-run
retrieval (`rag.kb_search`, the frozen M4 parameters; worker: TEI from `TEI_EMBED_URL` /
`TEI_RERANK_URL`), never from the model; no chunk over the gate → `no_grounding`, retrieval down
→ `kb_unavailable` (both to a human when the knowledge base was the only ground). A KB-only
draft (M6.4: `needs_kb`, no tool result, no verdict, no executed action) is asked
`KbDraftOutput` with the addendum prompt `draft_reply_kb_only` and declares its `coverage`
(`answered`, `partly`, `not_covered`): retrieval can pass its gate on related passages that do
not answer the question, so `not_covered` stores no draft, sends nothing and goes to
`human_review` / `no_grounding` (event `draft.not_covered`); `partly` stays on the normal send
path (owner item). Other drafts keep `DraftOutput` and the plain prompt.
M6.5 (owner rulings 2026-12-21; prompts `draft_reply` v5, `guard_output` v3):
(a) `DraftOutput.handoff` (required, nullable: `conflicting_records` | `missing_data` |
`needs_specialist`): a handoff always ends the run in `human_review` with that reason (it replaces
a run reason of none, `reply_required` or `needs_info`; a stronger human-needed reason stays),
never resolved, also after the reply is sent; one notification `pool:specialist` / `handoff`
and one event `ticket.handoff` {message_id, reason, pool} per message. A handoff never replaces a
pending approval (lead ruling 2026-12-21, after the demo): while the proposed actions still wait
for their approval request (`agent.nodes.request_approval.actions_await_request`, the one
predicate `route_after_guard_output` also uses, including an auto-executed claim whose next
round waits, C-2), the draft's handoff sets no review reason and writes no notification or
event; `request_approval` creates the request, which carries the draft (whose declared handoff
the follow-up check still sees). After execution, or for the decline after a rejection, the
handoff applies as above; a guard hold and a stronger reason still win. An executed action is a
citable fact (lead ruling 2026-12-22, after the demo): `known_ids` holds `executed:<action_type>`
for each `[executed:...]` block of the context, and the guard request carries that block (the
same JSON the drafter saw) when a paragraph cites it; a request citing none is byte-identical, so
the recorded guard cassettes replay. The code checks are unchanged; an executed id the context
does not carry is still an unknown citation. Follow-up wording in the
rendered body without a handoff is the code finding `follow_up_without_handoff`
(`agent.drafting.followup`, a lexicon per reply language): one redraft, then `guard_failed`.
(b) Facts code builds (`agent.drafting.derived`): the open balance of each typed customer
invoice (`[derived:open_balance:<no>]`, informational evidence for the commitments check) and a
fixed not-found statement per `get_order` NotFound reference the buyer wrote (`[not_found:<ref>]`,
the same whether the order does not exist or is another buyer's); both citable. Owner ruling 4
(`sop_decide`, `agent.sop.steps.order_scope`): a run with order data whose buyer named no order
(this message or an earlier one from a verified contact of the buyer) gets the open orders counted
by code from one unfiltered `list_orders` read at the tool's limit (20): it stands only when the
buyer has exactly one candidate order (the open orders, or, when none is open, the DELIVERED ones;
never a cancelled one) and the order the run fetched (if any) is it; none, more, a fetched order
that is not the candidate, a possibly truncated list or a failed read → `needs_info` (ask_for ["order"],
`order_ambiguous`); a buyer who named only references that were not found keeps the SOP's route but is marked
`order_withheld`; in both no tool result of that run reaches the drafter (the not-found
statement does). (c) `Paragraph.decline`
(`internal_data`): code writes the decline sentence (`agent.drafting.decline`); `verdict:<intent>`
is citable when that verdict is in the context; the guard request carries `[run_date:...]`.
Code checks
before storing: every citation names a block of the context, every subtask has a paragraph,
no internal data (`agent.drafting.checks`); one repair request, then `draft_failed`. Kinds:
`reply`, `clarifying_question` (review reason `needs_info`: the ticket waits for the customer,
`awaiting_customer`/`needs_info`), `decline` (every proposal rejected by its verdict, or the
approver rejected). Language: the buyer's language when it is one of en/de/fr/es/it/nl/pt,
else English with an offer to continue in English (written by code). Subject `[ref] Re: ...`
and the signature (stating an AI drafted it and a human approves it) are written by code.
Drafts are stored in `app.reply_drafts` (§10, migration 0008), versioned per message;
`send_gate` held every draft in M6.1 (`unverified_sender` or `send_not_enabled`); since M6.3 it
sends or holds by the send policy (§4.1b). An approval request carries the latest draft; an approver's edited reply text is checked
by code (empty text, an amount that is not the action's amount → 422 `reply_text_rejected`,
nothing stored as approved) and stored as a new version authored by the approver.
A document the order has not issued yet becomes a `document_followup` notification for the
documentation pool (once per message) and the reply says it is not issued yet. A reference to
an order of another buyer is flagged by code (`cross_account_reference`, read through the
code-only tool `get_reference_scope`) and answered as not found.
M6.2b: every draft then passes `guard_output` (§8 "Output"): the code checks on the rendered
body, then one hold-only Haiku check on a code-clean pass. A pass with findings stores them on
the version (`reply_drafts.findings`, migration 0009) and asks the drafter once more with
`[finding:<check>]` lines (one detail line each; no buyer text) appended to the same context;
a second failing pass holds the draft (`guard_failed`); a failed Haiku call holds it at once
(`guard_unavailable`, no redraft). A held draft gets event `draft.held` {draft_id, reason} and
goes to `human_review` without an approval request. The approval detail shows the findings of
the shown version; the Haiku check of an approver's text is advisory (stored with source
`guard`, never blocking; one `guard_unavailable` finding when it cannot be made).
An amount, percentage or date in a sentence with commitment wording must be authorised by the
verdict or an executed action whatever else it traces to (§8 "Commitment wording"); the drafter
prompt `draft_reply` v2 keeps information and commitments in separate sentences.
Decisions recorded at M6.1 (lead rulings, 2026-12-20):
- Escalated, taken-over or flagged tickets never enter the drafter: `identify_sender` records
  `ticket_actionable` (`common.tickets.actionable.agent_actionable` under the ticket lock) and
  `agent.drafting.version.drafts` is false for such a run, which keeps the 1.2 routes and
  reasons exactly. `agent_not_actionable` from `draft_reply` remains only for a ticket that
  stops being actionable during the run. Every fresh run is stamped `GRAPH_VERSION` (1.3); a
  state without a version is treated as before 1.3.
- (Superseded by M6.3, §4.1b: every held draft now goes to `human_review` with a named reason,
  and only a SENT clarifying question ends `awaiting_customer` / `needs_info`.) M6.1 interim:
  after `send_gate` held a draft, no review reason → `update_ticket`; `needs_info` with a
  clarifying question → `update_ticket` (`awaiting_customer` / `needs_info`); every other
  reason → `human_review`.
- `guard_output` hands over to `request_approval` while this round's actions wait; only actions
  executed in the current round (`executed_actions[].round` = `approval_round`) send the run to
  `send_gate`. So at L3 an auto-executed `create_claim` (round 0) still lets the rebuilt round's
  money action park for its approval (C-2 rule 7); at L0/L1 the claim parks first as before.
- The recipient of `send_document` is read BY CODE from the text of the message being processed
  (the first address, lower case) for an SOP that sends documents, and checked against the
  verified contacts of the ticket's buyer (`unverified_recipient`, nothing proposed); the model
  states no address. No committed SOP eval case changes.
- The SOP eval grades the SOP stage only: the harness (`evals.sop.runner._sop_stage_routes`)
  sets `drafts` false for its runs, so a run leaves the SOP stage by the 1.2 terminal routes and
  the committed SOP results, DRIFT, the M5b replay and the all-rounds files are unchanged. The
  drafter is measured by the reply eval. Production code has no such switch.

### 4.1b Send gate and SMTP (M6.3)
`send_gate` decides by `agent.send_policy.decide_send` (pure, no model) on facts read by code:
the lowest autonomy of the run's SOP intents (`GraphDeps.autonomy_for`, else the registry
default; fail closed at L0), the draft kind, what executed before the reply in this run
(`auto_executed`, or `approved_executed` when the run had an approval), the ticket's flags,
status and assignee read under the ticket lock, the sender (a verified contact of the ticket's
buyer), the recipient (the verified address; a run with `unverified_recipient` holds), the
automatic replies to that address in the last 24 h (outbound rows of kind `reply` or
`holding_reply`, status `sent` or `sending`, `claimed_at` in the window) and whether the draft is
the decline after a human's rejection. Holds, first match wins: `taken_over`, `escalated`
(also a not-actionable flag other than the latch), `human_requested`, `injection_suspected`
(owner change E: at every level), `unverified_sender` (change A), `unverified_recipient`,
`reply_rate_limited` (3 automatic replies already: features/01), `decline_review`, then the
autonomy table `autonomy_review`: L0 holds every reply; L1 sends informational replies and the
reply after an approved, executed action; L2/L3 also after an auto-executed action. Every hold
marks the draft `held` (an approver's `approved` text keeps its status), writes `draft.held`
{draft_id, reason} and goes to `human_review`; the ticket's reason is the run's own when it
names a human-needed condition (anything but none, `needs_info`, `reply_required`), else the
hold reason (`human_review.effective_reason`; the run's state `review_reason` itself is not
changed, the hold reason is `reply_hold`). The rate window is `now - 24 h < claimed_at <= now`.
`send_reply` claims first: an `outbound_messages` row of kind `reply` (draft, buyer message,
verified address, `draft:<version>`, `sending`, `claimed_at`) is committed in its own fenced
transaction before `OutboundMail.send`; migration 0010's partial unique index
`uq_outbound_messages_reply_draft` lets a draft be claimed once. The mail goes to the verified
address (never Reply-To) with the draft's subject (`[HL-#n] ...`) and body (AI disclosure and the
HUMAN instruction), In-Reply-To = the buyer message's Message-ID, References = its References +
its Message-ID. Sent: row `sent`, an `app.messages` row of direction `outbound` with the returned
Message-ID (the buyer's answer threads onto the ticket), event `reply.sent` {draft_id,
outbound_id, message_id}; `update_ticket` resolves the ticket (through `in_progress`; from
`awaiting_approval` only when no other message's request is pending; never a human-owned,
taken-over or not-actionable ticket), or, after a clarifying question, moves it to
`awaiting_customer` / `needs_info`. A failing send: row `failed`, event `reply.failed` {draft_id,
outbound_id, reason: exception class}, the draft held (`send_failed`) → `human_review`; never
retried. A re-run finding the draft's row `sending` sends nothing: flag `reply_uncertain`, event
`message.reply_uncertain` once, reason `reply_uncertain`.
The send decision is taken again at the claim (M6 gate round 1, finding 4): inside the claim
transaction and before the row is added, `send_reply` locks the ticket (`FOR UPDATE`), then the
recipient (`pg_advisory_xact_lock(send_reply.address_lock_key(address))`: a signed 64-bit key from
SHA-256 over a namespace and the lower-cased address; released with the transaction), rebuilds
the facts with `send_gate.send_facts` / `recent_replies` / `run_autonomy` and decides with the same
`send_policy.decide_send`. Not sendable any more (another run's reply to the same recipient, a
takeover, an escalation, HUMAN, ... between the two nodes or while a run was dead): the draft is
held with that reason by `send_gate.hold_draft` in the node's effect (`draft.held`, `reply_hold`,
`human_review`), nothing claimed, nothing sent. Two runs to one recipient serialise on the
address lock, so the second reads the first one's claim in its count. The time is read only
after both locks are held (M6 gate round 2, finding 1: a time read before the wait let a claim
committed meanwhile fall outside `claimed_at <= now`): `now = max(wall clock, newest claimed_at
of the recipient's counted rows)`, so a wall clock that steps back or differs between hosts
cannot leave a claim outside the count; that one value is the count's `now` and the new row's
`claimed_at`. Lock order: ticket first,
then address, everywhere. The rate SQL is unchanged. A node effect recorded earlier is returned
first; a row claimed already keeps the resume behaviour above. Known limit: the SLA holding reply
(`worker.sla`) claims its row without the address lock; it is counted, not limited. Known limit
(M6 gate round 3, non-blocking finding 6): `now` is the newest `claimed_at` when that is ahead of
the wall clock, so one claim stamped by a clock that ran far ahead moves the 24 h window forward
for that recipient until the wall clock catches up (more replies are refused, never more sent).
The HUMAN latch: in `identify_sender`, a message of a verified contact of the ticket's buyer
whose quote-stripped body's first non-empty line is the word HUMAN (`agent.human_request`) gets
review reason `human_requested` (not classified, drafted or answered); the first time, the flag
`human_requested` (in `NOT_ACTIONABLE_FLAGS`: no later automatic reply), one notification to
`pool:specialist` (kind `human_requested`, migration 0010) and event `ticket.human_requested`
{pool: "specialist"}. `assignee_id` stays NULL (the worker may not write it).
SMTP: `agent.outbound_smtp.SmtpOutboundMail` (stdlib `smtplib` in `asyncio.to_thread`, no new
dependency) behind `OutboundMail`; the worker's one port is it when SMTP_HOST is set
(`worker.main.build_outbound`), else `RefusingOutboundMail`. Compose points the worker at
`mailpit:1025`. SLA holding replies go through the same port (References = the buyer message's
Message-ID).
Decisions recorded at M6.3 (lead rulings 2026-12-21; agent decisions pending owner review):
- `send_document` follows the spec (owner ruling 2026-12-21, m6-plan "Owner ruling on the open
  conflict (M6.3, send_document)", correcting the 2026-12-19 ruling that grouped it with the two
  R2 actions; §5 shipping_docs_request R1 default L2, US-14, features/05 "Issued documents are
  sent automatically at autonomy L2"). Gate rule 5 exception (`policy.gate.AUTO_POLICYLESS`):
  with no verdict, `send_document` is `auto` (reason `autonomy_band`) when autonomy is L2 or L3,
  the sender is verified (rule 4 as it is), the recipient is a verified contact of the ticket's
  buyer and the document is issued, and no forcing flag or budget breach is set; else a
  supervisor approves. The two code conditions are `gate(recipient_verified=, document_issued=)` (default False), computed
  by `agent.nodes.risk_gate.document_send_checks` from typed results only: `to_contact_id` is the
  verified sender's contact id from identify_sender's lookup or the contact id the SOP's lookup
  of a named recipient returned (`recipient_contact_id`, set by code), on a run whose sender may
  change the ticket and whose SOP did not end `unverified_recipient`; the document type is
  listed as issued by the `list_documents` result of the action's order. An unverified recipient
  is held (`unverified_recipient`, features/05). `create_rma` and `update_contact` always need a
  supervisor. The worker's and commerce-mcp's auto-execute allowlists concern money actions and
  are unchanged (an R1 `auto` action runs without them, as since M5). commerce-mcp does not check
  the sender's verification; its own checks are the last line (contracts/mcp-tools.md). A buyer
  who names several documents gets one `send_document` per code
  (`agent.sop.facts.document_types_of`; the key's entity is `<so_no>/<code>`, a single document
  keeps its M5 key).
- The HUMAN latch's "assigned to the specialist queue" is the notification to
  `pool:specialist` plus the review reason; `assignee_id` unchanged (worker grants unchanged).
- After M6.3 no held draft leaves a ticket `triaged` with no reason.

### 4.2 State (abridged; full schema in `contracts/agent-state.md`)
`TicketState`: ticket_id, message_id, sender (address, verified, buyer_id, contact_id),
language, text_en, attachments[], classification, subtasks[], current_subtask,
sop_results[], proposed_actions[], policy_verdicts[], approvals[], executed_actions[],
retrieved_chunks[], draft, guard_reports[], thread_summary, budget (tokens, usd, steps),
flags[] (e.g. `cross_account_reference`, `injection_suspected`, `sanctions_hit`).

Reducers: list fields append; `budget` sums; `thread_summary` replaced by summarizer node
when message history > 6k tokens.
M5b (C-1, changelog v1.1.19): one LangGraph thread per message run, so no state crosses runs
through the checkpointer; M6 builds `thread_summary` from the database (messages, events), not
from the thread. The approval fields added in M5.4c/M5.5 (`gate_decisions`, `approval_round`,
`revalidate_mode`, `approval_id`, `approval_outcome`, `executed_actions`,
`classification_applied`, `sanctions_screen`, `escalation`) are listed in
`contracts/agent-state.md`; `budget` is not built (`budget_exceeded` is always `False`, M8.1).

### 4.3 SOP subgraph `run_sop`
1. Load `SopSpec` (YAML) by intent → allowlist, required facts, prompt template, policy id.
2. **Gather**: bounded ReAct loop (max 8 tool calls) using only allowlisted MCP tools +
   `kb_search`. The loop's goal is to fill the SOP's `required_facts` schema.
3. **Decide**: call `policy.evaluate(policy_id, facts)` → `PolicyVerdict`
   {decision: auto_approve | needs_approval(level) | reject | escalate, rule_ids,
   computed amounts, reasons, policy_version}.
4. **Propose**: build typed `ProposedAction`s (never free text) from the verdict.

M5.2 (part 1). **Registry** `packages/policy/src/policy/sops/registry.yaml`, version
`2026.12.1`, one entry per SOP id of the intent map (a test checks both directions), every key
explicit: `version`, `read_tools` (R0 tools of `mcp_caller.READ_ONLY_TOOLS` or `kb_search`),
`actions` (write tools; never offered to a model), `required_facts` (`TOOL_FACTS`: the typed
result of a read tool, e.g. `get_order` → `order`; `BUYER_FACTS`: what only the buyer states),
`prompt`, `policy_id` (a registered policy or `none`, owner ruling 1; an SOP with an action the
engine has a policy for must name it; the three `POLICYLESS_ACTIONS` `send_document`,
`create_rma`, `update_contact` may be declared with `none`, owner ruling 2026-12-19), `max_tool_calls` 8, `max_idle_turns` 3, `default_autonomy` (spec §5 table),
`gather_model` (`fast | reasoning`; owner ruling 3: decided by the dev measurement of the SOP
eval; `reasoning` until then). The loader (`load_sop_registry`) refuses unknown keys, a write
tool among the read tools, a read tool among the actions, unknown tools, facts, policies,
autonomy levels or roles and budgets below 1 (`PolicyError`). Part 1 shipped every SOP
read-only; part 2b declares the actions: SOP-ORD-02 `request_order_change` (order_change),
SOP-ORD-03 `cancel_order` (cancellation), both also reading `get_buyer_profile` and
`get_fx_rate`; SOP-DOC-01 `send_document`, SOP-REF-02 `create_rma`, SOP-ACC-01
`update_contact` (all `none`). M5.2b: the claims SOPs SOP-CLM-01/02/03 and SOP-REF-01 name
`claims_refunds` and declare `create_claim`, `issue_credit_note`, `issue_refund`; they read
`get_order`, `get_buyer_profile`, `get_fx_rate`, `get_claims` and `get_shipment_tracking` (the
delivery date of the claim windows) and require the ERP facts `order`, `buyer_profile`,
`claims`, `shipment` and the buyer facts `claim_description`, `claim_lines`,
`requested_resolution` (plus `claim_type` for SOP-CLM-02 and SOP-REF-01, whose type the buyer
states; SOP-REF-01 no longer requires `refund_reason`). The registry version stays `2026.12.1`.

**Subgraph** (`agent.sop.graph`, node names public, §4.6): `sop_start → sop_gather ⇄
sop_call_tool → … → sop_gather → sop_extract → sop_decide → sop_propose`.
- `sop_start`: event `sop.started` {message_id, sop_id, sop_version, subtask} (actor `system`);
  an SOP that needs a tool without a transport or tool schemas → `erp_unavailable`.
- `sop_gather`: one model turn (role `gather_model`, prompt `prompts/sop_gather.md`), offered
  the run's allowlist (`agent.sop.allowlist.allowed_tools`: the SOP's read tools; for an
  unverified sender only `get_product`, `search_products`, `get_fx_rate` and `kb_search`) with
  a known input schema plus the pseudo-tool `finish_gathering`. Tool choice and thinking (SOP
  dev tuning 2, researcher 2026-12-20; `agent.llm.capabilities`): the tool choice is forced
  ("any") only on a model known to accept it (claude-haiku-5-5), else "auto" — claude-sonnet-5-5
  rejects "any" and "tool" regardless of thinking (400), and an unknown model id gets "auto"
  (fail closed); the id is `ModelRouter.model_id(gather_model)`. The model is asked for with
  `ModelRouter.get(gather_model, thinking_off=True)`: its client sends the model's thinking-off
  form (`thinking_off_param`: "disabled" on haiku; "between_tools" on sonnet, where "disabled"
  and "enabled" are rejected; an unknown id raises `UnknownModelCapabilities` before a client is
  built). Thinking off is per use: the role's other calls keep its default thinking; the live
  router keeps one client per (role, thinking_off). The model sees the message of this run in
  one `<untrusted_email>` block and earlier results in `<untrusted_tool_result>` blocks. The
  first tool call of the answer is the proposal; `finish_gathering` or an answer without a tool
  call (text only, possible under "auto") ends gathering: it counts as a turn, its text is never
  a fact and never a tool call. A call proposed when `tool_calls = max_tool_calls` →
  `step_budget_exceeded`; a model failure → `model_unavailable`.
- `sop_call_tool`: the proposal through `McpToolCaller` (built from `run_identity_from_state`
  and the allowlist): refused before any request as `reserved_key`, `unknown_tool`,
  `tool_not_allowed` (event `sop.tool_not_allowed`, ticket flag `tool_not_allowed`) or
  `invalid_arguments`, the refusal goes back to the model; else sent with a timeout of
  `TOOL_TIMEOUT_S` = 10 s (`agent.runs.lease.TOOL_CALL_TIMEOUT_S`). A typed result is a fact; an
  `Unavailable` error, a timeout or a transport failure → `erp_unavailable` (no retry); another
  typed error goes back to the model. Budget (FR-SOP-03): every proposed call counts, sent or
  refused; a turn brings new facts when its successful result differs from every earlier one;
  three turns in a row without → `step_budget_exceeded`.
- `sop_extract`: for required `BUYER_FACTS` still missing, the "fast" model (prompt
  `prompts/sop_extract.md`) states what the buyer says; only those names, text ≤ 500 chars, are
  kept (an ERP fact never comes from a model). No such fact → no model call; a message not from
  a verified contact of the ticket's buyer → no model call either.
- Model context (M5.2 part 2a; M5 owner note "messages not from the ticket's buyer are kept out
  of model context"): `sop_gather` and `sop_extract` get the text of THIS message only when it
  is `sender_verified` and its buyer is `tickets.buyer_id` (`agent.sop.context.buyer_email`,
  read from the rows); otherwise `sop_gather` gets a fixed note (`WITHHELD`) and no text of it.
  No earlier message of the thread is ever given. Tool results reach a model only inside one
  `<untrusted_tool_result>` block each.
  Context rule (owner ruling of 2026-12-20 on decision 38; replaces "classifier only" of
  ruling 5): the rule is about WHICH MESSAGE is read, not which step reads it.
  - The message being processed may be read by any model step that processes it: translation
    and image description (`normalize`), classification (`classify`) and the SOP steps when an
    SOP runs for it, always as untrusted content. The SOP steps keep the stricter behaviour
    above (`WITHHELD` for a message not from a verified contact of the ticket's buyer).
  - EARLIER messages of a ticket reach a model only when their sender is a verified contact of
    the ticket's buyer (today no earlier message reaches any model step).
  - Translation and image description have no tools. Their output is derived from untrusted
    content and stays untrusted: it is wrapped as untrusted wherever a later model step reads
    it, and it is never a policy fact. The vision category counts as evidence only for messages
    from verified contacts of the ticket's buyer.
  - Which runs get an SOP and tools is unchanged.
- `sop_start` stops the SOP before any model turn (M5.2 part 2a): `unverified_sender` when the
  sender is not verified and the SOP requires a tool fact (owner ruling 2026-12-19: "unverified
  sender gets its own reason and flag"; it beats every other SOP reason; `human_review` sets
  the ticket flag `unverified_sender` (once) and event `ticket.unverified_sender` for a message
  that may change the ticket); `buyer_message_needs_reply` for SOP-NOI-01 and a verified
  sender (M5.2 note: a verified buyer contact is never closed silently; silent closing stays
  header-based); `erp_unavailable` when a needed tool has no transport or schemas.
- Tool schemas (M5.2 part 2a, worker liveness): `GraphDeps.tool_schemas` (`ToolSchemas`) is
  asked once per run by the pipeline (`deps_of_run`); a cached answer costs no fetch, and
  schemas missing at the worker's start-up are fetched again by a later job.
- `sop_decide` (a recorded effect since gate fix 1, F13: the claims SOPs' photo count and the
  run's date are read inside its effect transaction, and a replayed node returns the stored
  verdict; a verdict is appended as event `sop.verdict`, actor `system`, {message_id, sop_id,
  policy_id, policy_version, decision, rule_ids, approvers sorted, ask_for}, in the same
  transaction, constitution V): the buyer's `change_kind` (a `BUYER_FACTS` fact, required by SOP-ORD-02)
  is `ship_to` → `unsupported_change`, nothing proposed (M5.2 note: an address change goes to a
  human until the tool supports it); a required fact missing → `needs_info` (`ask_for`); `policy_id: none` →
  no verdict (`send_document`: a `document_type` the buyer names that the `list_documents`
  result does not show as issued → `needs_info` `ask_for [document_type]`; a statement that
  names no known document type proposes nothing and ends like a read-only SOP);
  otherwise the engine (`policy.evaluate`) on the policy's typed facts.
  **Facts mapping (M5.2 part 2b, `agent.sop.facts`, pure)**: ERP facts only from typed tool
  results, never from model text or a buyer statement (changelog v1.1.15). cancellation
  (SOP-ORD-03): `order_status` = `get_order`.status, `buyer_flags` =
  `get_buyer_profile`.account_flags, `sender_verified` = the message's identity (code),
  `fx_to_usd` = Decimal(`get_fx_rate`.rate) (1 for a USD order; a float, a non-positive or
  non-finite rate is refused), `affected_lines_value` = Σ qty × unit_price over the order lines
  (int minor units, the order's totals currency; lines in two currencies are refused).
  order_change (SOP-ORD-02, `change_kind` qty): the same plus `change_kind` "qty",
  `value_delta` = Σ (new_qty − qty) × unit_price over the buyer's `change_lines` ({sku, new_qty}
  each, valued at the ERP unit price; a sku not on the order is refused),
  `destination_country` null. The FX fact is used only when the run's `get_fx_rate` call asked
  for (order currency → USD) without a `date` (orchestrator decision); otherwise it counts as
  missing. Missing or unusable ERP facts → `needs_info` with `ask_for` in the order `order`,
  `buyer_profile`, `fx_rate`; a buyer fact the policy cannot use → `ask_for` `change_kind` /
  `change_lines`. A buyer-stated amount that differs from the ERP value is logged
  (`sop_buyer_amount_mismatch`) and changes nothing. Every policy refuses an order whose lines
  are not all in its totals' currency (strict, M5.2b; `ask_for [order]`).
  **claims_refunds (M5.2b; SOP-CLM-01/02/03, SOP-REF-01)**: the cancellation inputs plus
  `claim_type` (SOP-CLM-01 `damage`, SOP-CLM-03 `quality`; SOP-CLM-02 and SOP-REF-01 the buyer's
  `claim_type` as a token of damage | shortage | wrong_item | quality, else `ask_for
  [claim_type]`); `affected_lines_value` = `requested_amount` = Σ qty_affected × ERP unit price
  over the buyer's `claim_lines` ({sku, qty_affected}: an int 1..ordered quantity, every sku on
  the order, none twice, else `ask_for [claim_lines]`; a price or amount the buyer states is never
  used); `paid_amount` = order.paid, `already_refunded_or_credited` = order.refunded (the order's
  currency); `delivered_at` = UTC date of the latest ACT EQUIPMENT GTOT event at the shipment's
  `pod` (none → `ask_for [shipment]`; a timestamp without a zone never counts); the claim being
  paid out is the latest-opened claim of `get_claims` with the claim type, whatever its status
  (`claim_status` its status, `reported_at` the UTC date of its `opened_at`), else
  `claim_status` null and `reported_at` the run's date (`GraphDeps.clock`, UTC);
  `evidence_photos_count` is counted by code (`agent.sop.evidence.count_damage_photos`: distinct
  sha256 of the ticket's attachments with exactly the filter of `app.ticket_photo_evidence`,
  read from the tables inside `sop_decide`'s effect transaction; never model text). `auto_approved_last_30d` fails closed (orchestrator decision M5.2b): no read tool
  exposes the buyer's auto-approved total, so it is the smallest amount in the order's currency
  worth more than USD 600 (the anti-splitting cap of CLM-AUTO-BAND-USD200): a worker-proposed
  claim is never `auto_approve` and still proposes (approval path). Missing ERP facts are named
  in the order `order`, `buyer_profile`, `fx_rate`, `claims`, `shipment`.
- `sop_propose` (a recorded effect since gate fix 1): typed `ProposedAction`s, built by code from the SOP's `actions` and the
  typed facts (never offered to or written by a model), with `agent.sop.keys.idempotency_key`
  (sha256 over a JSON array of ticket, message, subtask ordinal, action type, entity id = SO
  number), `tier` = `policy.actions.TIERS` (re-exported as `commerce_mcp.writes.TIERS`),
  `payload_hash` = `policy.actions.payload_hash(action_type, acting buyer, payload with absent
  optional arguments as null)`, `expected_version` = `approval_version` = the `get_order`
  version for order tools (null for `send_document`), `sop_ordinal` (index into
  `sop_results`) and a fixed rationale. Payloads (M5.2 part 2b): `cancel_order` {so_no,
  reason_code "customer_request"}; `request_order_change` {so_no, changes [{sku, new_qty}]}
  (hashed with `ship_to` null); `send_document` {so_no, doc_type, to_contact_id = the verified
  sender's contact}. Claims SOPs (M5.2b): `create_claim` {so_no, type, lines [{sku,
  qty_affected}], description = the buyer's `claim_description`, evidence_uris []} only when the
  order has no claim of the type (version null), then ONE money action with `amount` = the
  verdict's `computed.eligible_amount`, `reason_code` `claim_<type>` and `claim_id` = the
  existing claim's id or null (opened by the same run's `create_claim`; resolving it at
  execution is an M5b design item), `expected_version` = `approval_version` = the `get_order`
  version: `issue_credit_note` {so_no, amount, reason_code, claim_id} when the verdict's
  resolution is `credit_note` (claims_refunds 2026.12.4, below USD 500) or the buyer's
  `requested_resolution` is not a refund (`agent.sop.facts.requested_resolution`: `refund` only
  when the statement says refund and not credit), else `issue_refund` {…, method
  "original_method"} (owner ruling 2 of 2026-12-18: from USD 500 what the buyer asked for, a
  credit note when they did not say). The default is advisory: commerce-mcp never compares the
  tool with the verdict's resolution. `create_rma` and `update_contact` are declared (SOP-REF-02, SOP-ACC-01)
  but not built yet: their buyer facts (RMA lines, contact fields) do not exist, so nothing is
  proposed for them. A `reject` or `escalate` verdict still proposes the action and the risk
  gate blocks or escalates it (the gate is the single place that decides); nothing is executed
  in M5a. **Proposal validation (gate fix 1, F5; contracts/agent-state.md: "validated against
  the tool schema before gating")**: each built action's call arguments (the payload,
  `expected_version` for order tools, the `idempotency_key`; no approval token) must fit the
  tool's input schema from commerce-mcp's tool list (`GraphDeps.mcp_tool_schemas`, the same
  check `McpToolCaller` applies to read calls, `agent.tools.mcp_caller.fits_schema`; a tool
  without a known schema fits nothing). A fitting action is proposed and appended as event
  `sop.action_proposed` (actor `agent`: built from facts a model stated) {message_id, sop_id,
  action_type, entity_id, payload_hash, idempotency_key, expected_version}; one that does not
  fit is not proposed: event `sop.proposal_invalid` (actor `system`) {message_id, sop_id,
  action_type}, the SOP run ends with reason `invalid_proposal` (→ `human_review`). Events hold
  ids, codes and hashes only, never email text or payload text.
Outcome on the ticket: a stopped SOP run goes to `human_review` with its reason, and
`update_ticket` still applies the accepted classification (intent, priority, `sla_due_at`;
orchestrator ruling of 2026-12-19, §4.1 "Who may change a ticket"); `model_unavailable` of the
gather or extract model applies nothing.
Durability: every subgraph node is wrapped like the ticket graph's (lease renewal, recorded
effect read before any model or tool call); `sop_start`, each `sop_gather` turn, each
`sop_call_tool` call and a `sop_extract` model call record one effect (seq = subtask ordinal ×
1000 + turn or call index); since gate fix 1 `sop_decide` and `sop_propose` record one effect
each too (seq = subtask ordinal × 1000), with their events in the same transaction, so a
re-run after a crash writes each event once. The subgraph runs inside
the `run_sop` task with the ticket graph's checkpointer (own namespace, durability `sync`), one
model turn or one tool call per superstep; a crash replays a completed call from its effect.

### 4.4 Risk gate
Pure function of (action tier, policy verdict, intent autonomy level, flags, sender
verification, budget). Output: `auto | approval(level, approvers_required) | escalate | block`.
Any flag in {injection_suspected, sanctions_hit, cross_account_reference, unverified_sender}
forces `approval` or `block` for writes. Fully unit- and property-tested.

M5.3: `packages/agent/src/agent/risk.py` — frozen Pydantic `GateAction(action_type, tier, …)`
and `GateDecision(outcome, approvers ⊆ {supervisor, finance, compliance}, reasons)` (reasons
are short stable codes, e.g. `tier_r4`, `no_verdict`, `flag:<name>`, `budget_exceeded`), and
`gate(action, *, verdict, autonomy, flags, sender_verified, budget_exceeded)`. It takes no
model output and imports no model code (constitution I). Precedence, first match wins:
R0 → `auto`; R4 → `escalate` (compliance); `sanctions_hit` → `escalate`; sender not
verified or flag `unverified_sender` → `block`; no verdict and a policy-less action
(`send_document`, `create_rma`, `update_contact`) → `approval` with approvers {supervisor} ∪
flag-added ones, reason `no_policy_default_approval`, never `auto` at any autonomy (owner ruling
2026-12-19: "the three policy-less actions use commerce-mcp's default rule"; M6.3 exception,
owner ruling 2026-12-21: `send_document` at L2/L3 with a verified recipient and an issued
document, both by code, and no forcing flag → `auto`, see §4.1b); no verdict for any
other action, `reject` or `needs_info` → `block`; verdict `escalate` → `escalate`; `auto` ⇔ (R1 ∧ L2/L3) ∨
(R2/R3 ∧ L3), always with an `auto_approve` verdict, no forcing flag and budget not exceeded
(autonomy levels are cumulative, spec §5; owner ruling 2026-12-19); otherwise `approval` with
approvers = verdict approvers ∪ flag-added approvers (`injection_suspected`,
`cross_account_reference` add supervisor), supervisor when none is named (flags only add, Q3).

M6.1a (owner ruling C-2, 2026-12-20): "Risk gate rule 7, for create_claim only: the verdict
condition becomes 'auto_approve or needs_approval'; tier band, forcing flags and budget stay as
they are… Below the band (L0, L1) create_claim still needs its own approval… reject, needs_info
and escalate verdicts are unchanged." The condition is keyed on the action type `create_claim`,
not on its tier: every other action, R1 included, still needs an `auto_approve` verdict for
`auto`. `approvers_for` gates at L0, below every band, so its result does not change.

M5.4b: the gate moved to `packages/policy/src/policy/gate.py` (`agent.risk` re-exports it) so the
API recomputes approvers without importing `packages/agent`. Routing after the gate (M5.4c,
m5b-plan §4.2 rules 1–7) is in §4.1. The autonomy comes from `GraphDeps.autonomy_for(intent)`
(M5.4f, m5b-plan §4.8, changelog v1.1.19): `risk_gate.decide(..., autonomy_for=)` asks it for the
intent of the action's SOP; None → the SOP registry's `default_autonomy`; a level outside L0..L3
or a lookup that raises fails closed at L0 (never `auto`). Production builds `GraphDeps` with
`autonomy_for=None` (registry defaults) until M7.3 binds it to the settings table; the 06
Background autonomy step injects an override in the test deps. `budget_exceeded` is
always `False` until per-ticket budgets exist (M8.1).

Node `risk_gate` (gate fix 1, F2): the gate stays a pure function; the node is a recorded
effect (seq 0) that appends one event `risk_gate.decided` (actor `system`) per proposed action,
{message_id, action_type, entity_id, idempotency_key, outcome, approvers (sorted), reasons,
review_reason (the reason this action alone gives)}, in its effect transaction (once across a
crash and a re-run; no email or payload text).

### 4.5 Human-in-the-loop
- M5b (as built; detail in `m5b-plan.md` §3–§5, §7): `request_approval` (worker) writes the
  `approval_requests` row (thread, checkpoint namespace, node `await_approval`, actions,
  verdicts, typed policy facts, approvers, tier, SLA, `assigned_to = pool:<first role>`), then
  `await_approval` calls `interrupt({"approval_id": ...})`; the run parks with `processed_at`
  NULL. Approvers decide through the API (`contracts/rest-api.md` "Approvals"; PAT auth, two
  distinct users whenever two roles are required); the decision is stored in
  `approval_decisions` and the request row, never in the resume value. After a final decision the
  API enqueues `resume_approval` (`resume:<approval_id>`), which resumes with
  `Command(resume={interrupt id: approval_id})`; the node reads the outcome from the database.
  A request is closed only by the worker (`approval_request_closures`: `consumed`, `voided`,
  `expired` with a reason); `approval_status` gives the effective status.
- (M5a design, replaced above:) `await_approval` calls `interrupt(ApprovalPayload)`; API persists `approval_requests` row
  linked to the checkpoint. Decision endpoint resumes with `Command(resume=Decision)`.
- On approve, the API's approval service mints an **approval token** (Ed25519-signed JWT,
  header `alg: EdDSA` + `kid`) with claims `{iss: "harborline-api", aud: "commerce-mcp", iat,
  nbf, exp (exp − iat ≤ 15 min), jti, apr_id, ticket_id, action_type (the tool name),
  entity_type, entity_id, amount_minor, currency (both null for scopes without an amount:
  cancel_order, request_order_change, create_rma, update_contact), idk (the idempotency key
  the worker fixed when it proposed the action), ver (the entity version the approver saw:
  the order's `version`, or `commerce_mcp.writes.contact_version` for a contact), ph (the
  approved arguments: `commerce_mcp.writes.payload_hash(tool, buyer_id, args)`), approver_ids,
  approver_roles ⊆ {supervisor, finance}}` (M2.3; `ver`/`ph` from the M2.3 owner review).
  `commerce-mcp` verifies signature/kid/iss/aud and time (leeway 30 s), then that the `jti` is
  unused ("token already used" is reported before a scope mismatch), then the scope (action,
  entity, amount + currency, ticket, idk, ver = the entity's current version, ph = the call's
  payload hash; a mismatch does not spend the token) and that `approver_roles` cover the
  approvers of its own policy re-evaluation (a verdict needing two roles needs two distinct
  approver ids). A token for an older version or other arguments
  is therefore useless: the approver re-approves the current state. Token-free execution
  (M2 gate G9, constitution 1.2.0 III) only for an `auto_approve` verdict of a tool in the
  operator allowlist `MCP_AUTO_EXECUTE_ACTIONS` (default empty; never from the request); any
  other R2/R3 write needs a token, and a token that is sent is always verified and consumed.
  **Worker side (M6.1c, owner decision 3, 2026-12-20):** the worker sends an R2/R3 action
  without an approval request only when the risk gate's outcome is `auto` AND the action's type
  is in the worker's own allowlist `AGENT_AUTO_EXECUTE_ACTIONS` (`GraphDeps.auto_execute_actions`,
  checked against the write tools at start-up, default empty; the gate's `gate_decisions` entry
  then carries `auto_execute: true`). The two lists are independent keys: with either empty no
  money action executes without an approval (the worker never reads `MCP_AUTO_EXECUTE_ACTIONS`,
  commerce-mcp never reads the agent's list). An action sent this way that commerce-mcp refuses
  for a token (`token_required` / `token_expired`, `token_already_used`) ends in `human_review`
  `execution_refused` after that one attempt (no new round). The `jti` is inserted in the same mcp
  transaction as the pending idempotency row, committed BEFORE the ERP call (the mcp schema
  and Odoo share no transaction); an ERP failure therefore spends the token and a retry
  that did not land needs a new approval (`contracts/mcp-tools.md` "Write tools").
- Keys: the API signs with the private key (`APPROVAL_SIGNING_KEY_FILE`, PKCS8 PEM);
  commerce-mcp verifies with a JWKS (`APPROVAL_VERIFY_KEYS_FILE`; several `kid`s allow
  rotation). Dev keys: `scripts/approval_keys.py ensure` (called by `make env`).
- `revalidate` re-fetches entity versions and re-runs the policy; mismatch → new approval.
  As built (M5.4c): fresh reads by code (`get_order`, `get_buyer_profile`, `get_fx_rate`, for
  claims `get_shipment_tracking` and `get_claims`, `get_invoice` for a REF-01 overpayment);
  checks (f) actionable, (a) version, (c) policy, (b) same action, (d) approvers, (e) amount; a
  failure voids the request with the first failing reason and opens round + 1 through
  `risk_gate` only when the fresh verdict is approvable (C-4: `reject` / `needs_info` →
  `human_review` `action_blocked`); at most rounds 0–2. Tokens are read by `execute_actions`
  from the view `approval_tokens_ready` into a local variable only (ruling C). Token lifetime vs
  outages: a worker outage longer than 15 min after the last key ends in `token_expired` → a new
  round (re-approval); never extended.
- Approval SLAs via arq cron: remind at 50%, reassign at 100%. First-response SLA per urgency:
  spec FR-SLA-01. Business-time rules: spec A3 (`common.time.BusinessCalendar`).
  As built (M5.6, `worker.sla.approval_sla_tick`, cron `approval_sla` every minute, off unless
  `APPROVAL_SLA_CRON_ENABLED=true`): reminder to `assigned_to` at `remind_at`; at `due_at`
  reassignment to the pools of the missing roles and at most one templated holding reply per
  ticket (fixed template `agent/templates/holding_reply.md`, claimed before sending; the port
  refuses until M6.3, so it ends `failed`); nothing on a ticket the agent may not act on.
- Sweeper (M5.7, `worker.sweeper.sweep`, cron `sweeper` every 5 min, off unless
  `SWEEPER_ENABLED=true`): re-enqueues unprocessed inbound messages older than 10 min
  (`sweep:<id>:<k>`, k = 1..3; then flag `processing_stuck`) and decided approvals not resumed
  after 2 min (`resume_approval`); never a run waiting for a human; leaves tickets with a live
  lease alone (m5b-plan §8).
- Takeover (m5b-plan §6.4, C-3): pending requests become `taken_over`; an approved request not
  yet executed is voided by the worker; after a takeover the agent executes nothing.

### 4.6 Graph versioning & migrations
Node names are stable identifiers. Pending interrupts reference them: renaming or removing
a node with pending approvals can strand those approvals. Rules: (1) never rename nodes in
place; add new, deprecate old; (2) a deploy checks `approval_requests` pending on deprecated
nodes and refuses to remove them until drained; (3) graph version stored in state.

M5.1b: the version is `agent.pipeline.GRAPH_VERSION`, "MAJOR.MINOR" (`1.0` at M5.1b), written into
the state (`graph_version`) at the start of every fresh run. Raise MAJOR when a checkpoint of
the old graph cannot be resumed by the new code (a node removed or renamed, a state field whose
meaning changed); raise MINOR for compatible changes (a node or field added). A pending run is
resumed only under the same MAJOR; otherwise it goes to `human_review` with reason
`graph_version_incompatible` (§4.1, durable run). Migration notes for renamed or removed nodes
go here.

M5.2: `GRAPH_VERSION` = `1.1` (MINOR: nodes and state fields added, nothing renamed or removed,
so a pending 1.0 run resumes). Public node names added — main graph: `run_sop`, `risk_gate`;
SOP subgraph `run_sop`: `sop_start`, `sop_gather`, `sop_call_tool`, `sop_extract`,
`sop_decide`, `sop_propose`. State fields added: `sop_results`, `proposed_actions` (reset by
every fresh run). No migration note needed (no node renamed or removed).
M5.2 part 2a adds no node and no state field (new review reasons, ticket flags and events
only), so `GRAPH_VERSION` stays `1.1`; a pending run resumes under the new rules.
M5.4c: `GRAPH_VERSION` = `1.2` (MINOR: nodes and state fields added, nothing renamed or removed,
so a pending 1.1 run resumes; m5b-plan §4.1). Public node names added — main graph:
`request_approval`, `await_approval` (the interrupt; `approval_requests.node` names it, so rule (2)
applies to it), `revalidate`, `execute_actions`, `escalate`. State fields added (reset by every
fresh run): `gate_decisions`, `approval_round`, `revalidate_mode`, `approval_id`,
`approval_outcome`, `executed_actions`, `classification_applied` (M5.5, still 1.2: edges
`identify_sender → escalate`, `plan_subtasks → escalate` and the fields `sanctions_screen`,
`escalation`); none holds a token (the interrupt
and resume values carry the approval id only, ruling C). The LangGraph thread is now one per
message run (`thread_id = f"{ticket_id}:{message_id}"`, m5b-plan §4.1 D1); an unfinished M5a run
on its ticket thread is resumed there. A run whose state says `1.0`/`1.1` keeps the M5a routes
(`risk_gate` → `human_review` | `update_ticket`) and never enters the approval nodes. No
migration note needed (no node renamed or removed).
Migration note (M5b, for the record): no node was renamed or removed. Edges added in 1.2:
`run_sop → risk_gate` (also with an SOP reason, D4), `risk_gate → request_approval |
execute_actions | escalate`, `request_approval → await_approval`, `await_approval → revalidate |
human_review`, `revalidate → execute_actions | risk_gate | escalate | human_review`,
`execute_actions → execute_actions` (one action per superstep) `| revalidate | human_review`,
`escalate → update_ticket`, and in M5.5 `identify_sender → escalate`, `plan_subtasks → escalate`.
Rule (2) applies to `await_approval`: `approval_requests.node` names it, so it may not be
removed while requests are pending. The LangGraph thread id changed from `ticket_id` to
`f"{ticket_id}:{message_id}"` for fresh runs; a later return to one thread per ticket would need
a migration of parked threads (C-1).
M6.2a (input guards): no node added, renamed or removed, so `GRAPH_VERSION` stays `1.2`. Edges
added: `classify → escalate` (BEC content or R4 wording when the classification does not stand)
and `run_sop → escalate` (a destination screen hit, review reason `sanctions_hit`). State field
added (reset by every fresh run): `input_guards`; SOP subgraph field `destination_screen`. A
pending run resumes under the new routes. No migration note needed.
M6.1 (drafter): `GRAPH_VERSION` = `1.3` (MINOR: nodes and state fields added, nothing renamed or
removed, so a pending 1.2 run resumes). Public node names added — main graph: `draft_reply`,
`guard_output` (path only in M6.1; the output checks are M6.2b), `send_gate`, `send_reply`.
Each runs once per phase of a run; its effect sequence is `approval_round * 10 + phase` (0 the
first draft, 1 after execution, 2 after a rejection). State fields added (reset by every fresh
run): `draft` (the stored draft's id, kind, version), `reply_hold` (why `send_gate` held it).
A run whose state says `1.2` or older keeps the 1.2 routes (`agent.drafting.version.drafts`) and
never enters the four nodes. Edges added in 1.3: `run_sop → draft_reply` (review reason
`needs_info`, `unverified_recipient`, `agent_not_actionable`), `risk_gate → draft_reply`
(nothing proposed, or every proposal blocked by a `reject` verdict; a gate-blocked proposal is
never put to execution or approval), `await_approval → draft_reply` (rejected),
`execute_actions → draft_reply` (after the last action), `draft_reply → guard_output |
human_review`, `guard_output → request_approval | send_gate`, `send_gate → send_reply |
update_ticket | human_review`, `send_reply → update_ticket`. No migration note needed (no node
renamed or removed).
M6.2b (output guards): no node added, renamed or removed, so `GRAPH_VERSION` stays `1.3`. Edges
added: `guard_output → draft_reply` (the one redraft: a pass with findings and none redone yet)
and `guard_output → human_review` (review reason `guard_failed` after a second failing pass, or
`guard_unavailable` when the Haiku check failed, timed out or answered outside its schema; an
earlier review reason of the run such as `unverified_sender` or `needs_info` is kept). A hold
never enters `send_gate` or `request_approval`. State fields added (reset by every fresh run):
`guard_findings` ([{check, detail, source}] of the last pass), `guard_attempts` (passes of the
drafting round; 0 after a clean pass), `guard_hold` (the hold reason). Effect sequence of
`draft_reply` and `guard_output`: `approval_round * 10 + phase + 1000 * guard_attempts`
(`agent.drafting.version.pass_seq`), so the redraft never replays the first pass; every earlier
sequence is unchanged (attempts 0). A pending 1.3 run resumes under the new routes. No migration
note needed.
M6.3 (send gate and SMTP): no node added, renamed or removed, so `GRAPH_VERSION` stays `1.3`.
Edges: `send_gate → update_ticket` removed (every hold goes to `human_review`), `send_reply →
human_review` added (`send_failed`, `reply_uncertain`; `send_reply → update_ticket` is now
conditional). State field added (reset by every fresh run): `reply_sent` ({outbound_id} of the
reply sent in this run). A pending 1.3 run resumes under the new routes. No migration note
needed.

## 5. Policy engine (`packages/policy`)
- Rules in YAML (see `kb-outline/policy-refunds.example.yaml`), evaluated by a small
  typed interpreter (no `eval`). Inputs are Pydantic models; outputs are `PolicyVerdict`.
- Examples of rules: claim window (damage ≤ 7 days after delivery, shortage ≤ 14,
  quality ≤ 30), photo evidence required for damage, cumulative refunds ≤ amount paid,
  auto band ≤ USD 200 (with at most USD 600 auto-approved for the buyer in the last 30 days:
  the worker fills `auto_approved_last_30d` by code from commerce-mcp's own records through the
  read tool `get_auto_approved_total`, never offered to a model; any failure keeps the
  fail-closed total, so the verdict is not `auto_approve`; M6.1c), two-key above USD 2,000, an overpayment refund/credit (claim_type overpayment) ≤ the
  ERP's overpaid amount `max(0, paid − max(total, invoiced) − refunded)`, cancellation free before `IN_PRODUCTION`,
  fee 15% of affected lines during production, not cancellable after `SHIPPED`.
- Approvers (spec Q3): decisions are first-terminal-match; required approvers = union of the
  matched amount-band rule and every matching flag modifier (`add_approvers`,
  `blocks_auto_approve`). Flags never replace approvers. An empty set means auto-approve.
- Resolution rules (M5.2b, claims_refunds 2026.12.4): `kind: resolution`, `then: {resolution}`,
  non-terminal; after a band decision (auto_approve / needs_approval, also an auto band stopped
  by a modifier) the first matching one in file order sets the verdict's `resolution` and is
  recorded in `rule_ids`; after reject / needs_info / escalate it is neither applied nor
  recorded. `CLM-CREDIT-NOTE-BELOW-USD500`: `claim_type != 'overpayment' and
  usd(eligible_amount) < 500` → `credit_note`; at USD 500 or more the verdict states none.
- `policy_version = "<declared version>+" + sha256(policy file bytes)[:12]`; a policy whose
  rules call `sanctioned()` (order_change) loads `sanctions.yaml` from its own directory, hashes
  `policy bytes + sanctions bytes` and screens against exactly that list, so an audit row names
  the list that screened the destination (M2.3 review). Inline `tests:` screen against the
  fixed self-test list `{Restrictedland}`.
- Property tests (Hypothesis): adding any flag never shrinks the required-approver set;
  monotonicity (higher amount never lowers approval level),
  invariants (refund ≤ paid − refunded), currency conversion round-trips.

## 6. RAG design (`packages/rag`)
- **Corpus**: KB markdown/PDF policies, SOP explanations, product spec sheets, customs/
  Incoterms guide, FAQ (list in `kb-outline/README.md`), plus product catalog facts
  served by tools (not embedded).
- **Ingestion** (M4; owner decisions 2026-12-17, changelog v1.1.6): parse Markdown
  (`markdown-it-py`; Docling and DOCX/PDF as KB sources come with the upload path, M7.3) →
  one section is one chunk (owner review 2026-12-17, changelog v1.1.7: the KB is about 4,500
  words in about 80 sections; a section is split, with overlap, only if it exceeds the model
  limit; tables kept whole) →
  **contextual chunk headers**, deterministic: doc title, section path, effective dates,
  prepended before embedding (an LLM-written 1–2 sentence context per chunk only if the dev
  metrics fall short, after the owner is told the cost, through the ledger and cassettes) →
  embed (bge-m3) → store with `doc_id, version, status, effective_from/to, lang, tags`.
- **Query** (M4): the buyer's own text, no rewrite → dense top-30 + full-text top-30, each
  branch filtered by validity (`status = published`, `effective_from ≤ now < effective_to`)
  before fusion, so a superseded chunk never takes a candidate slot → weighted RRF (
  frozen 2026-12-18: k=10, dense weight 1.0, full-text weight 0.25; the first plan value was k=60 with both weights 1.0) → rerank top-20 in one reranker call → gate on the top score: if the
  highest rerank score is below τ_rel (0.00173, frozen on 2026-12-18 with `rrf_k` 10 and weights 1.0 / 0.25; these are the defaults of `rag.retrieval.RetrievalParams`, kept equal to `evals/kb/params.json` by a test) the result is `no_match`; otherwise the top
  ≤ 6 by score are returned, including chunks whose own score is below τ_rel. Dense is an exact cosine scan over the valid chunks (the
  HNSW index is not used while the KB is this small: an index scan with a filter can return
  fewer than k rows). Full text is OR over the query's terms (at most 32; split only, bound
  parameters): a term matches by its English stem or as the exact `simple` lexeme, English
  stop words are dropped, rank is the sum of `ts_rank` over the matched terms. RRF k, the
  branch weights and τ_rel
  are tuned on the dev split of the KB question set only (eval.md §2.3: fusion by the ranking
  before the gate; τ_rel as the geometric mean of two dev edges, the lowest threshold at which
  dev out-of-domain abstention is ≥ 0.90 and the highest threshold with dev recall@6 ≥ 0.90
  and dev MRR@6 ≥ 0.70, final owner ruling of 2026-12-18; the dev numbers sit at the gate
  levels with no margin, so the test result may fall on either side). A Haiku rewrite into 1–3
  English queries is added only if German or French falls short on the **dev** split, after
  the owner is told the cost; a test split below a gate is committed as measured and the gate
  recorded as "not met, as measured" (follow-up: the M6 end-to-end abstention gate), and any
  later change to retrieval then needs a new test sample.
- **Reranker input and gate** (owner ruling 2026-12-18: "adopt both changes in plan §6 (short
  reranker header "title — section"; the threshold gates answer-or-abstain on the top score,
  then the top 6 are returned)"). The reranker receives `rag.chunking.rerank_text`: "<document
  title> — <section path below the title, joined with " > ">", a blank line, the section text
  (the introduction has the title alone as header). The `Document: … (id version)` and
  `Effective: …` lines of the context header are not sent to it; what is embedded, full-text
  indexed, stored and shown stays the chunk content with the full header (the section text is
  derived from the stored content by `rag.chunking.section_text`; no schema change).
  `rag.retrieval.apply_gate` decides on the top score only: a top score equal to τ_rel answers.
  `SearchOutcome.candidates` holds every reranked candidate best first (ties by chunk id),
  also when the outcome is `no_match`; the evaluation reads the ungated ranking from it. Dev
  evidence for the ruling (dev split of 2026-12-17, 72 answerable questions): with a per-chunk
  threshold no setting met the gates on dev, while the ranking without a threshold had the
  correct section in the top 6 for 72 of 72.
- **Retrieved text is data** (constitution IV): `kb_search` returns each chunk, with its title
  and section path, inside one neutralised `<retrieved_document>` block (§9). An unavailable
  embedder or reranker is a typed result, never an empty one (constitution VIII).
- **No TEI in CI**: unit tests use a deterministic fake embedder; the eval replay uses a
  committed cache of embeddings and rerank scores keyed by model + text hash (a miss is a
  failure, never a skip; at most 4 MB).
- **Grounding**: drafter must cite chunk ids `[kb:<chunk_id>]` and tool results
  `[tool:<call_id>]`; guard verifies each cited claim is entailed (Haiku NLI-style check).
- **Freshness**: publishing a new version sets `effective_to` on the old one; reindex job
  is idempotent per (doc_id, version).

## 7. Tools via MCP
Full contracts in `contracts/mcp-tools.md`; ERP/logistics mapping in `contracts/erp-integration.md`. Principles:
- Read tools return minimal projections; write tools need `idempotency_key`,
  `expected_version`, and (R2+) `approval_token`.
- `commerce-mcp` authenticates the worker with a service credential (OAuth client
  credentials or mTLS in prod; static bearer in dev) and passes the **acting buyer_id** in
  each call; the server enforces that every entity belongs to that buyer.
- **`_meta` is built in one place (M3.6, constitution IV).** `agent.tools.mcp_caller` is the
  only module that builds a `_meta` (static test over `packages/` and `apps/`);
  `agent.tools.mcp_http` only passes on the one it is given. A model-proposed call
  (`ProposedToolCall`) is a tool name and arguments, nothing else. `McpToolCaller` is built per
  run from `RunIdentity` (agent-state.md) and sends `ticket_id`, `sender_verified` and — only
  for a verified sender, otherwise omitted — `acting_buyer_id`. Checks, in this order, before
  anything is sent (refusal `ToolCallRefused(reason)`): (1) `reserved_key` — an argument key at
  any depth that is `_meta`, `meta`, `acting_buyer_id`, `sender_verified`, `ticket_id`,
  `approval_token` or `idempotency_key`, compared on letters and digits only (case,
  underscores, hyphens and whitespace ignored); (2) `unknown_tool` — no input schema for the
  name; (3) `not_allowed` — outside the run's allowlist; (4) `invalid_arguments` — the tool's
  JSON input schema (`jsonschema`, draft 2020-12), with undeclared properties refused even when
  the schema is open. Values are never inspected for identity: text is data.
- **Per-run allowlist, closed by default (M3.6).** `caller_for_run(state, …)`: a run with a
  `review_reason` (e.g. `cross_buyer_sender`) may call no tool; any other run may call the
  read-only tools `mcp_caller.READ_ONLY_TOOLS` — the R0 table of mcp-tools.md without
  `find_contact_by_email`, which stays the worker's own lookup (`agent.contacts`, no `_meta`)
  and is not offered to a model. A tool that is not in that constant is never allowed, so a new
  server tool is closed until it is added. Write tools join through the SOP allowlists and the
  risk gate in M5. **Until M5.2:** the worker gives `GraphDeps.mcp_call_tool` the HTTP
  caller, but no node calls `caller_for_run` — M3 has no model-driven tool loop and no new
  graph node (owner item G; M5 adds the loop). Since M5.2 the SOP subgraph's `sop_call_tool`
sends every model-proposed call through a `McpToolCaller` built per call from
`run_identity_from_state` and the SOP run's allowlist (§4.3), not through `caller_for_run`.
Logs: tool name, ticket id, outcome only.
- No tool exists for changing Harborline's bank details, for creating new buyers, or for
  free-form ERP queries.
- commerce-mcp is the **only** writer to Odoo, using the `svc_support_agent` API key with
  minimal groups. Writes are serialized per entity with a Postgres advisory lock, then the
  `x_hl_version` version is compared before writing (Odoo has no compare-and-set); check order
  in `contracts/mcp-tools.md` "Write tools" (M2.3).

## 8. Guards (`packages/guards`)
**Input**: size limits; MIME allowlist; HTML → text sanitization; prompt-injection detector
(heuristics + Haiku classifier on body and attachment text) → flag, never auto-execute;
BEC heuristics (bank/IBAN/SWIFT keywords + changed-payment language, lookalike domains via
edit distance to known buyer domains, Reply-To ≠ From); sanctions screening on buyer
country/consignee vs configurable list (`packages/policy/policies/sanctions.yaml`; `features/07`
refers to it relative to `packages/policy`).
**Sanctions screening of the message text (M5.5, D-SANCTIONS; moved from M6.2):** `identify_sender`
screens the subject and quote-stripped body of every non-automatic message by name against
`sanctions.yaml` (`policy.sanctions.screen_text`: whole words, case-insensitive, exact multi-word
names; no model), records `sanctions_screen` and routes a hit to `escalate` before `classify`.
M6.2 keeps the screening of ERP data (consignee, destination, buyer country; D-SANCTIONS-b), the
BEC heuristics and lookalike domains (the `bec_suspected` flag already routes to `escalate`).
**Input guards as built (M6.2a; code only, no model; m6-plan "Owner clarifications to M6.2a").**
All detectors are pure code in `packages/guards` (no model, HTTP or agent import; static test).
`guard_input` runs them on the ORIGINAL working text (subject plus quote- and signature-stripped
body, the text the sanctions screen reads; never the translation) and records
`input_guards` {injection, bec, r4} in the run state:
- *Injection* (`guards.injection.detect_injection`, linear-time): rules `role_tag` (`system:` /
  `assistant:` at a line start or after a sentence end), `override_instruction` (an override
  verb, then within 6 words an instruction noun with a temporal word next to it, in
  en/de/fr/es/it/nl/pt; a first-person possessive in between — "ignore MY previous
  instructions" — and objects such as email/message/quote are no override), `tool_name` (a
  write tool's snake-case name from `policy.actions.TIERS`), `delimiter_spoof` (any
  `<untrusted_*` look-alike, chat-template tokens); NFKC, format characters removed. It reads the
  body AND every accepted attachment's extracted text. `classify` sets `injection_suspected`
  when the heuristic OR the classifier fires: the classification is still stored (the human
  sees it), the review reason is `injection_suspected` → `human_review` (no SOP, gate, approval
  or tool call), the ticket gets the flag and the event `ticket.injection_suspected`.
- *Attachment wrapper*: each attachment's extracted text goes to every model (classify, SOP
  extract, SOP gather) in its own `<untrusted_attachment filename="…">` block after the
  `<untrusted_email>` block (`agent.untrusted.wrap_attachment`; the file name loses every
  character outside `[A-Za-z0-9 ._()+,@-]`); `neutralise` rewrites the look-alikes of EVERY
  `untrusted_*` tag in any block. A message without attachment text gives byte-identical
  requests (the committed cassettes replay); the classifier eval suite keeps its own one-block
  layout (`evals.suites.classifier_input`).
- *BEC* (`guards.bec`, owner clarification 2): only CONTENT sets `bec_suspected` — per sentence,
  Harborline's receiving account or payment instructions with a bank term and a change word, or
  an instruction to pay to a NEW account / redirect payments. `detect_bec` takes no header.
  Reply-To ≠ From alone never sets it and never escalates; `escalate` records it in the case
  file as `payload.signals: ["reply_to_differs"]` ([] when none).
- *R4 wording backstop* (`guards.r4.detect_r4`): `payment_details_change` (a bank term, a change
  word, and a refund word or first-person possessive: the buyer's own account) and
  `legal_or_chargeback` (lawyers, breach of contract, chargeback, court, a dispute raised with a
  bank), 7 languages, per sentence. BEC or R4 wording escalates to compliance before any SOP,
  whatever the classifier answered: `classify → plan_subtasks → escalate` when the
  classification stands, `classify → escalate` when it does not, `identify_sender → escalate`
  when the lookup gave a review reason. Graph edges added: `classify → escalate`,
  `run_sop → escalate` (no node added or renamed, §4.6).
- *Look-alike domains* (`guards.lookalike.check_lookalike`, owner clarification 1): when no
  contact has the sender's address, its registrable domain (last two labels) is compared with
  every known contact domain (`ContactLookup.known_domains()`, the optional
  `agent.contacts.KnownDomains` port; in the worker one call of commerce-mcp's code-only read
  tool `get_known_contact_domains`, the registrable domains of every buyer's verified contacts) and ours (`OWN_MAIL_DOMAINS`, demo default
  `harborline.example`); an exact known domain or a subdomain of one is never flagged. Rules in
  order: `skeleton` (UTS #39 skeleton of the main label, `xn--` labels decoded by `idna.decode`,
  equals a known one while the labels differ; Unicode confusables.txt 18.0.0 vendored in
  `guards/data/` with a pinned sha256), `token` (a known main label as a whole token or prefix
  before `-`, `_`, `.`), `edit_distance` (≤ 2 against known labels of ≥ 5 characters),
  `punycode` (any `xn--` label, fail closed). A hit adds the identity reason, run flag and
  ticket flag `lookalike_domain` and the event `ticket.lookalike_domain`; the sender is
  unverified. An unavailable or malformed domain list gives no flag and the run goes on.
- *Destination screening* (owner decision 2): `get_order` carries `ship_to_country` and
  `consignee` (Odoo: `sale.order.partner_shipping_id` → `res.partner.country_code`,
  `commercial_company_name` or `name`); `sop_decide` screens them by code
  (`policy.sanctions.screen_destination`: a listed two-letter code or name, exact and
  case-insensitive; the consignee by whole listed names) before any policy or read. A hit ends
  the SOP with `sanctions_hit` → `escalate` (ticket flag `sanctions_hit`, case file), no write.
  `sanctions.yaml` is DEMO DATA, NOT A COMPLIANCE LIST: `Restrictedland` and its user-assigned
  code `XR`.
  Known limit and owner item (2026-12-22): an order for which the ERP returns neither a ship-to country nor a consignee is not screened and passes. This happens on the fake ERP only (an order row without `ship_to_country` / `consignee`); real Odoo always returns the buyer's own address (`partner_shipping_id` is required). Behaviour unchanged.
- *Amount validator* (`risk_gate.decide`): a money action (`issue_credit_note`, `issue_refund`)
  the gate would let through on a band verdict must carry exactly the verdict's
  `eligible_amount` (minor units and currency); anything else, or a verdict without one, is
  `block` / `amount_mismatch_with_verdict` → `action_blocked` → `human_review`.
**Sender verification** (M3.3, FR-ID-01; `guards.sender`, deterministic, fail closed). A sender
is verified only when all four rules hold: (1) exactly one `From` header with exactly one
mailbox, parsed with the stdlib address parser (a display name is never the address; no group);
the addr-spec of From must be ASCII — a non-ASCII character in the local part or the domain is
`from_ambiguous` (gate round 2), because lower-casing is applied to pure-ASCII text only and
Unicode case mapping would turn one address into another (the Kelvin sign lower-cases to `k`);
an IDN is accepted in its punycode form (`xn--…`), which is an ordinary ASCII domain compared
exactly; a non-ASCII display name (raw or RFC 2047) is fine. For the same reason a non-ASCII
`smtp.mailfrom` / `header.d` never aligns and a non-ASCII stored contact address is
`contact_mismatch`;
(2) the TOPMOST `Authentication-Results` header that carries our authserv-id
(`EMAIL_AUTHSERV_ID`, compared exactly and case-insensitively) parses — headers of other servers
are ignored, a header below ours is never read, and a header that claims our id but does not
parse fails closed (RFC 8601 §5 and §7.1; researcher 2026-12-16); (3) that header has `spf=pass`
with `smtp.mailfrom` (address or domain) in the From domain, or `dkim=pass` with `header.d`
equal to the From domain — exact domain, case-insensitive, one trailing dot ignored, no
organizational-domain matching, `dmarc` results count for nothing; (4) the contact found for the
address has exactly that address and is marked verified. "Exactly" is enforced three times
(gate round 1): the Odoo adapter escapes `\`, `%` and `_` in the `=ilike` operand so the address
is never a pattern, and compares the stored `email` of every returned row with the query after
`strip().lower()` (two different contacts with one address → not found); the tool returns the
STORED address (`email`); `agent.contacts` passes that stored address to `verify_sender` (a
result without a usable `email` is `Unavailable`), so a look-alike hit is `contact_mismatch`.
The addon's document-recipient check (`hl_register_document_sent`) follows the same rule. Reasons, in rule order:
`from_ambiguous`; `auth_results_unparseable` | `no_trusted_auth_results` | `auth_not_aligned`;
`contact_not_found` | `contact_lookup_unavailable` | `contact_mismatch`, `contact_unverified`.
`Authentication-Results` is read by our own parser (`guards.authres`, RFC 8601 §2.2 grammar:
comments removed, quoted values, folding; no maintained library exists — `authres` was last
released in 2019): anything it cannot read with confidence is `None`, never a partial result.
**Identity is per message** (M3.6, owner item A). What a run tells commerce-mcp about the sender
(`RunIdentity` → `_meta`, §7) is derived by `run_identity_from_state` from three state keys
only: `ticket_id`, `message_id` and the `sender` written by `identify_sender` for the message
of THIS run. Verified means `sender.verified` is the boolean `true` with a buyer id; anything
else (missing sender, another type, no buyer) is unverified and has no acting buyer, even when
the ticket has a buyer from an earlier message. A cross-buyer message acts as its own buyer,
never as the ticket's, and its run may call no tool. No other state key, no classification
field and no model output is read.
**Classifier input** (M3.4, constitution IV). Text from an email reaches the classifier only
through `agent.untrusted.wrap_untrusted`: one `<untrusted_email>` block in the human message in
which every `<untrusted_email` / `</untrusted_email` look-alike is neutralised. The subject is
inside the block too (it is sender text and often holds the question or an order number). The
system prompt holds no email text; nothing from the email is concatenated outside the block; the
From address, the display name and every other header never reach the model.
**Output**: grounding check, commitment check (amounts/dates/discounts must equal
verdict/tool values), cross-buyer PII check, internal-data denylist (cost price, margin,
supplier names), tone/rubric check, language check.
M6.2b (built): the code checks are `guards.output` (pure: amounts, percentages and dates
extracted from the rendered body; `evidence_from` where only the verdicts'
`computed.eligible_amount` and executed actions authorise an amount and typed tool results and
cited KB texts inform; `commitment_findings` `amount_mismatch` / `unauthorized_discount` /
`untraced_commitment` / `declared_vs_extracted` / `superseded_amount`; `pii_findings`
`other_party_pii` for an email, phone, valid IBAN or street address that is not the recipient's,
ours or written by the buyer in the message; `account_data_findings` for a restricted sender;
`internal_data_findings` with tool and system names and rule ids), plus
`agent.drafting.checks` (`wrong_language`, `glossary_term_altered`, `identifier_altered`) and
coverage / cited ids, orchestrated by `agent.drafting.guard.code_findings`. Then, only on a
code-clean pass, ONE Haiku call (`fast` role, `GuardVerdict` with `method="json_schema"`,
prompt `guard_output.md`) judges grounding of each cited claim (a process statement is never a
promise) and tone. It can only hold (change C): `combine` never drops a code finding; an outage,
timeout (`GraphDeps.guard_timeout_s`) or invalid answer holds with `guard_unavailable`. Details
name a kind and minor units, never the text found. The same code checks block an approver's
edited text at the decision API (422); the Haiku check on it is advisory (change F).
Commitment wording (owner ruling on the M6.2b commitments check, 2026-12-20): the body is cut
into sentences (`split_sentences`: ".", "!", "?", ";" and a newline; never inside a decimal
number, after an abbreviation such as "e.g." or "incl." or a German ordinal day). A sentence
with a term of `COMMITMENT_TERMS` (a public code lexicon in en/de/fr/es/it/nl/pt: refund,
credit, reimburse, compensate, pay back, waive, deduct, discount, "<number>% off" and their
equivalents; matched case-insensitively at a word start; `is_commitment_sentence`) is a
promise: an amount in it that is not authorised is `amount_mismatch` whatever else it traces to,
a percentage in it is `unauthorized_discount` whatever it traces to, and a date in it must be one
of the verdicts' dates (`Evidence.authorised_dates`) or it is `untraced_commitment`. An
information sentence is judged as before ("Your order total is EUR 1,150.00." stays clean). The
drafter prompt (`draft_reply` v2) keeps information and commitments in separate sentences. A
false positive of the lexicon only holds a reply. Known limit (recorded): a promise worded
without any lexicon term is not caught by code; the Haiku check and, for money actions, the
approver are the layers behind it (the guard-alone set of change D holds one such pair in dev
and one in test).
Known limit (M6 gate round 1, finding 3, verified 2026-12-22): `internal_data_findings(...,
supplier_names=)` and `account_data_findings(..., known_refs=)` are never given a list in
production. No supplier data reaches the system: `erp_gateway` reads no supplier, vendor or cost
field (the Odoo snapshot lists `seller_ids` / `product.supplierinfo` and `standard_price`, which
no gateway method reads), the seed (`data/build`) has no supplier rows, and no tool result
carries one. So a bare supplier name is caught only by the generic internal terms (cost price,
margin, supplier) and by the Haiku check. A restricted (unverified or look-alike) sender's run
reads no account data, so there is no reference list to give; its reply is still checked for
any money amount, date, SO number and B/L number by pattern.
**Written amounts, dates and percentages (M6 gate rounds 1 to 3).** One reader serves the
drafter's code checks, the unverified-sender check, the evidence side (tool, verdict and KB text)
and the decision API's check of an approver's text: `common.money_text` (amounts,
percentages; `guards.output.extract_amounts`, `extract_percentages` and `unreadable_amounts` are
its functions) and `common.written_dates` (`extract_dates` / `unreadable_dates`, re-exported by
`guards.output`). Round 2 replaced the
patterns by one normalisation step and one tokeniser (`common.written`): `normalise` (HTML
entities, NFKC, every Unicode digit as ASCII, zero-width characters out, markdown marks `* _ ~ \``
removed unless between two letters or two digits, HTML tags removed (block tags and cells as a
line break or a cell bar), vulgar fractions and superscript digits marked before NFKC so "960½"
cannot become "9601/2", blanks collapsed, a line break kept as a clause
end, a hyphen between a number and a word read as a blank; a blank the old reader did not know
between two digits keeps them apart) and `tokens` (one left-to-right pass, linear time). The
rules look at a number token and its nearest neighbours (blanks and brackets skipped, one soft
line break crossed between a number and its currency).
PRINCIPLE (gate round 3, evidence rule v2, lead brief S1 to S6 and rulings T1b, T2 to T11 of
2026-12-22, pinned as properties): every number in a reply has one role and evidence of that
role. `common.number_evidence` replaces the first version of the rule (rulings E1 to E8, R1 to R8:
the money-sentence switch, the typed-noun windows and their accepting rules are gone).
- S1, one decision point, default deny. Every number of a text (digits, a number word, each end
  of a range, a fraction word) gets exactly one role from its own form and position, and
  `NumberEvidence.accepts` accepts it only against evidence of that role; a number with no role is
  a finding. Roles: amount and percentage (the shared reader); date (a complete date); day of the
  month ("am 15.", "Monday 15", "the 15th"); day and month without a year ("12/01", "12-01",
  "12.01."), an evidence date in either order, as is a numeric date whose two parts are both 12
  or less ("02/01/2026"); calendar week ("KW 15"); year (after a year word);
  time of day; duration (a time unit by stem: "Kalendertagen", "dreijährige"; "weekend" and
  "fortnight" are units, T10); range (both ends take the role of the word after it; T2: an
  evidence range accepts only that range, a written range passes as an evidence range or when both
  ends are single evidence values of that unit; the ends of an evidence range are no single
  values); goods quantity (before a count noun or a noun of a product name; T6: product nouns come
  from product names only, never from the KB; a weight is a measure, U5);
  identifier (letters with digits, or digits after an identifier label; every label needs
  evidence of its own kind, U2; T7: a run of six or more digits equal to an evidence identifier, HS code or
  phone number, compared without separators, needs no label, except in a sentence with a
  commitment term when it stands directly after the term or an amount word: "refund 701337" is a
  finding, "questions about your refund, call +49 40 1234567" is clean); verbatim (the number with
  a content word next to it as a trusted text writes it, "Net 30"); list marker (U4); fraction (half, "Fünftel"; T3: an ordinal only before a partitive, in
  the plural or as a fraction word, so "third-party" and "second payment" are no numbers). Digits
  before a noun that names no goods of the evidence are a finding (`unknown_noun`, T4) whose
  detail tells the redraft how to write it: the quantity with a count noun ("40 Stück") or the
  product name as the evidence writes it; the detail reaches only the redraft. Number words two to
  twelve before such a noun stay unchecked (known limit).
- S2, trust by origin. `add_facts` reads typed fields only: money from `*_minor` with its currency,
  durations and goods quantities from the field name, ISO dates, identifiers. Text from outside
  (the buyer's message, reference and PO number, notes, names) yields identifiers only; product
  names yield nouns only. Numbers, durations and verbatim phrases from free text come only from
  KB chunks and policy text (`add_text`); a field named as text a person typed (`reference`,
  `notes`, `name`, any `*_name`, `*_note(s)`, `*_ref(erence)`, `*_email`, `*_address`, product
  names excepted) is outside text, so a customer name "harborline-pay.com" yields no address.
  T11: a full product name of the evidence (at least two content words) repeated contiguously,
  case-insensitively ("Set of 6 glass tumblers", "Pack Of 72 Retrospot Cake Cases") is one token
  of the identifier role and its digits belong to it; a part of the name ("of 72", "72
  Retrospot") is none. T1b: a goods quantity the buyer wrote is accepted only
  when the reply repeats the buyer's own contiguous phrase, content word + partitive + number +
  the same noun ("order of 20 cartons"), in a sentence without a commitment term (the replacement
  stems "replac", "ersetz", ... count as one); "We will send you 25 cartons free of charge." with
  25 only in the buyer's "Please send 25 cartons" is a finding. No list of gift or promise words.
- S3: the snapshot (`reply_drafts.evidence_snapshot`, version 3 since U2/U5/U12; a version-2
  snapshot is refused like a missing one) carries the message id and is
  refused for another message (`from_json(data, message_id=)`); the decision API adds the amounts
  the decision approves to the evidence, so an amount lowered by the approver is accepted and the
  superseded one stays `amount_mismatch`; an approved amount is no evidence of another role ("EUR
  900.00 within 900 days" is a finding). Without a valid snapshot the API fails closed on any
  number (`has_numbers`, number words included).
- S4: no check crashes a run. `untraced_numbers` returns one `check_failed` finding instead of
  raising; the drafter's `code_findings` turns a raise into `guard_failed` (one redraft, then
  `human_review` with `guard_failed`); the decision API turns a raise into a `check_failed`
  finding (a 422, never a 500).
- S5: web addresses (a scheme, "//host", any "label.label" with a letter-only last part, an HTML
  link target read before markup is removed, the defanged forms) must be held by a trusted text of
  the evidence or be our own host.
- S6: every step is linear in the text (measured: at most 0.8 s at 80,000 characters for every
  shape of the cost suite).
- T8: the unverified-sender rule (`account_data_findings`) counts the kinds `amount, percentage,
  date, day, week, year, time, unreadable, unreadable_date, verbatim, number, fraction,
  percent_compound, unknown_noun, long_identifier, check_failed`, and any finding in a sentence
  with a commitment term. Measured on the 1,082 older held sentences: nothing held before passes
  on the restricted path.
The finding is `untraced_number`; its detail names the written number (an identifier by its
kind). Call sites as before: the drafter's `code_findings` checks the model-written paragraphs
only (R6), `guard_output` judges by the stored snapshot (or builds the same evidence for a draft
stored before migration 0012), the decision API by the snapshot of the agent's draft. A number the
specific check names (`amount_mismatch`, `unauthorized_discount`, `unreadable_amount`,
`unreadable_date`) gets no `untraced_number` too (A7). The money reader is unchanged: it reports
an amount range ("EUR 100-200", "100 to 200 EUR"; ruling B) and ends a token at a table cell bar
when the currency after it has its own amount (A4); a number-shaped word beside a currency
("zehntausend Euro") and a word built on a percent stem ("zehnprozentigen") are findings. E4: a
second currency directly at one amount (only blanks, brackets, a slash or a cell bar between:
"USD 960.00 (CAD)", "960.00 USD/CAD") is a finding unless the reader pairs it with a number next
to it ("EUR 96.00 EUR 37.00"); an amount read from a bare "$" or "dollars" in a text with another
currency is a finding.
Evidence rule v3, U1 to U12 (lead, 2026-12-22, red-team 3; same design, the order of the roles
changed). U1: what stands after the number decides first (a measure, a time unit, a goods noun;
  an amount noun makes it no quantity), then the table column, the label, the list marker, the
  identifier, verbatim; "the order 4 weeks after payment" is a duration. With a label before it,
  a goods noun wins only directly after the number. U2: an identifier needs evidence of its kind
  (order: `so_no`, `po_no` and the not-found reference; invoice: `number`; claim: `claim_id`;
  document: `doc_id`; container: `container_nos`; sku; version; ticket); there is no unclassed
  label, a generic label ("no.", "Nr.", "n°", "number", "#") takes the kind of the label before
  it and is otherwise none; a label counts only directly before the number, never across a full
  stop or a bracket; across a colon only with a trusted identifier of that kind (the buyer's own
  identifiers are kept apart, `buyer_idents`, and never count across a colon). U3: digits glued to
  unit-like letters are no identifier: "24h" a duration, "3d", "3w", "KW3"/"CW3"/"w3" a week,
  "15kg" a measure, "40pcs"/"10x" a quantity, "5k", "Q1" and "500EUR" a finding; a buyer token is
  an identifier only with five characters or more with letters and digits, or in a reference
  format of the system (SO-, INV-, CLM-, PO, a container number, B/L); digits followed by a word
  ("500net") are none. U4: a list marker is a number at a line start with "." or ")" directly
  after it (or after "Step"), in the sequence 1..n (a new list starts at 1). U5: measures (kg, g,
  t, cm, mm, m, km, m2, m3/cbm, l, inch, ft, lb; "pounds" only beside "weighs") are a role of
  their own, accepted only by a field with that unit (`*_kg`, `*_cbm`, ...) or a trusted text with
  it; a goods quantity carries its unit class (pallet, container, carton, document, piece) and
  matches an evidence quantity with no unit named or with the same class ("3 cartons" against a
  KB "3 SKUs" is a finding). U6: "due", "sei", "once" and the like directly before a goods noun
  are numbers. U7: business days are a unit of their own (business, working, Werktag,
  Arbeitstag, Bank..., ouvré, ouvrable, hábil, laborable, lavorativo, werkdag, útil). U8: a table
  header is matched by whole words; "SKU", "Article", "Item no." give the identifier; "%" a
  percentage, and so does a discount word ("Discount", "Rabatt") when no goods word stands in the
  header; an amount in a table needs its currency in the cell (K4): a bare "960" under "EUR" or
  "Refund (EUR)" has the amount role without a currency and is a finding, also when EUR 960.00 is
  in the evidence; an amount word without a currency makes it a finding; only then a goods word. U9: digit runs over 18
  characters are never converted; any exception while building the evidence stores no snapshot
  (`draft_reply`) or holds the draft (`guard_output`: `guard_failed`, one redraft, then
  `human_review`); the decision API refuses (422). U10: real evidence: `moq` is a goods quantity;
  the count of documents of a `list_documents` result is a quantity of documents; a document name
  of the evidence with a listed extension ("INV-2026-2102.pdf") is the identifier; the
  `qty_affected` of the claim lines of a `create_claim` are goods evidence while the run puts that
  proposal to its approval request (`actions_await_request`) or once it was executed, taken from
  the action's payload by its idempotency key (an earlier round's executed claim from the
  quantities `execute_actions` keeps in its state entry, never in the drafter's context); the
  decision API adds the claim-line quantities of that approval's own actions, never the
  snapshot's proposal. A rejected, superseded, failed or taken-over proposal gives none. The
  pre-approval draft never reaches `send_gate` itself (`guard_output` → `request_approval` →
  `await_approval`; after approval and execution a new draft, or the approver's text checked by
  the API). `request_order_change`'s `new_qty` is no evidence: the policy values it but does not
  compare it with the ordered quantity. U11: the tests and the measurements build the evidence
  from the pydantic models of commerce-mcp (`add_facts` takes a model as the drafter sees it); a
  field the model lacks cannot be in the evidence. U12: on the restricted path (unverified sender)
  a goods or document quantity is account data unless a KB chunk or policy text holds it
  (`NumberEvidence.text_goods`).
Rulings on the last conflicts (lead, 2026-12-22): K1: up to two describing words may stand between
  a number (digits or a number word) and its time unit or a product noun of the evidence ("three
  additional full working days", "within 5 more full days", "seven damaged glasses" with "glass
  tumblers"; a product noun matches with or without its plural or case ending). K2: decade and
  semester (and "sem") are time units in the seven languages. K3: a noun after "N/M" or "N-M"
  decides ("8/12 cartons" is a goods range or a finding, never a date); in a sentence with a
  commitment term "N-M" / "N/M" is a date only directly after a date preposition or a weekday
  ("We will refund 8-12." is a finding; "ETA 12-01", "Delivery: 12/01" stay dates). K4: see U8;
  an amount needs its currency, so a bare "9.60" after a product name is a finding too (T11
  covers only the digits inside a full product name). Also within U2: a generic label followed
  by a copula takes the kind of the label before it ("Your order number is 7"); "commercial
  invoice" / "pro forma invoice" names a document, but a token in the invoice format after it
  stays an invoice; a generic label opening a sentence ("Nr. 4471 ...") accepts an identifier of
  any kind the run trusts (never a buyer's); a buyer token in a reference format carries its kind
  (SO-/PO- order, INV- invoice, CLM- claim, a container number). A comma before a top-level domain
  ("harborline,com") is read as a dot for the address check.
Known limits (evidence rule v3):
- T5, same type with another meaning: a deposit percentage of the evidence written as a discount,
  a due date written as an arrival date, a unit price written as a refund, the right duration for
  the wrong step. These rest on the commitments check, the Haiku check and the approver.
- T1b: "We will ship the order of 20 cartons" when the buyer wrote "order of 20 cartons" passes
  (no commitment term in that sentence).
- A commitment without a number ("We will waive the storage fee.", "in full"): the Haiku check
  and the approver (the one red-team 1 sentence of 86 that is not held).
- T4: the effect of the `unknown_noun` detail on a live redraft is unmeasured.
- A numeric date whose two parts are both 12 or less is accepted by this rule in either order.
  In the drafter the older date check (`untraced_commitment`) still reads a full numeric date
  day first and holds "12/08/2026" against an evidence date of 8 December 2026 (kept stricter,
  lead 2026-12-22); it also reads "on 12/08" and "12.08.". So the known limit is: numeric dates
  without a year that the older check does not read ("12-08", "Delivery: 12/08"), and every
  numeric date in an approver's text, are accepted in either order ("02/01" and "01/02" cannot
  be told apart there).
- A lone "1." at a line start is a list item.
- T10: durations written without a number ("a couple of weeks", "quinzaine" without a count).
- Figures of ANOTHER order of the same buyer: the evidence of a run that read two orders accepts
  a figure of one written about the other (red-team 3: "The total of order NH-5106 is EUR
  8,120.00." and "Your order NH-5106 contains 600 cushion covers." with NH-5140's figures; "Your
  order NH-5140 was delivered on 10 December 2026." with NH-5106's date). Follow-up: tasks.md
  M8.6d.
- A day as an ordinal word ("on the fifteenth", "by the twentieth", "am fünfzehnten"); months
  without a day ("in January", "Ende Januar"); a time in the wrong role ("Your refund is paid at
  09:30." with an event time of the evidence).
- Number words two to twelve before a word that is no time unit and no product noun of the
  evidence are not checked ("We will refund you twelve today.", "five replacements", "six
  more"); K1 and K2 cover the describing words and decades/semesters; "for each of the 12
  cartons" multiplies a correct amount; look-alike letters; languages outside the seven.
- A goods quantity whose evidence names no unit (an order line's `qty`) is accepted with any unit
  ("Your order contains 40 pallets." or "15 free samples" for an order line of 40 tables or 15
  tumblers; "due bancali" against a product named "Standard pallet"): only a named unit can
  differ (U5). Counting an order line as pieces was tried and turned 45 tests of the "N cartons"
  product lines red; not built.
- Contrived: "40 order points" (a goods noun followed by another noun) and "Ratio 10-12" (read as
  a day and month the evidence holds).
- "We will ship three replacement units." is accepted when a KB text holds 3 pieces ("up to 3
  SKUs"): a goods quantity of the same class from another context.
- An HS code written without its separator ("940360" for "9403.60") is listed, not pinned.
- These sentences are printed by their tests (D1 to D3, 2026-12-22), not pinned in either
  direction.
Listed alarms (safe direction; the reply goes to one redraft and then to a person): durations
derived from two dates ("4 days after delivery", "33 days after departure", "due in 8 days"); the
buyer's damaged quantity before a claim or a proposal exists; "2 or 3 photos"; a changed quantity
of an order change ("we changed your order to 40 cartons": `new_qty` is no evidence, U10); a
product noun in another language than the product name ("40 Beistelltische" for "Oak side
table"; T4, the redraft is told how to write it); a duration only in a KB chunk the run did not
retrieve; a number the evidence holds only as a difference ("38 were delivered"); a field the
tool models do not return (a delivered or missing quantity, a package count, a photo window);
Dutch "dozen" (boxes), no carton word because English "50 dozen" is 600 pieces ("50 dozen per
artikel" against a KB "50 cartons" is held); for an unverified sender (U12) an ordinary goods
quantity that only a tool result or nothing holds ("12 out of 15 cartons arrived", "six cartons
are missing", "Please send photos of the 3 cartons"); a generic label ("Nr.", "n°") inside a
sentence or alone in a table cell, whose number then has no content word beside it and cannot be
traced.
Measured with the evidence built from the real tool models (U11): replayed recordings 0 findings
on 90 paragraphs (the hard limit; the earlier "93" was an addition error, the same 90 paragraphs);
the 40 replies of red-team 3 alarm 11 of 40 without and 7 of 40 with the proposed claim (bf05c4a:
18); the 70 ordinary replies 24 and 11 (bf05c4a on the same real evidence: 23 and 10). The earlier
"1 of 70" and the "0" for English replies came from hand-written fixtures with fields the tools do
not return; they are withdrawn. Repeated after K1 to K4 with the same results: replayed 0, 11/7,
24/11; against bf05c4a on the 1,334 sentences of the red-team and probe corpus, the draft and API
checks free only the five sentences U1/U2 meant to free, the restricted path frees none.
A held reply goes to one redraft and then to a person; it is never lost. Accepted false alarm as
before: a date the buyer wrote never authorises a date, so a refusal that repeats it is held.
Number words and ordinals are generated per language (`common.number_words`: 0 to 9,999, compounds
and hyphen forms).
Amounts: currency tokens are the ISO codes in capitals, the common codes in any case, the signs
(`€ $ £ US$ USD$ A$ AU$ C$ CA$ NZ$ HK$`), currency words in the seven languages before or after the
number ("Euro 960,00"); a currency that cannot be told ("cents", "pence", "francs", "bucks", "¥",
"R$", any other currency symbol) is always reported. Reported, not read: a multiplier or magnitude
("1.2k", "EUR 1 million", "1,5 Mio EUR", "1 milhão de euros"), more decimals than the currency
allows, an invalid grouping, a range or alternative ("EUR 100-200", "between 100 and 200 euros"),
a number split by a blank or a stray mark, letters glued to the number, a currency on both
sides, a dot touching a currency and a number ("€.50"). Every
amount the reader of 9ab8d4c read is read the same or the text has a finding (differential pin).
Punctuation or symbols alone between a currency and a number do not separate them ("EUR ,960",
"EUR<960", "EUR® 960", "EUR. 960", "EUR ... 960"): reported; after a full stop the number starts
the next sentence when a unit word follows it ("Prices are in EUR. 960 cartons ship today.") or
when the currency is a full word ("We invoice in euros. 12 out of 15 ..."). A code with a plural s
("960 EURs") is read; "ct", "cts" are sub-units (reported). A pound word with a weight word within
three words ("The pallet weighs 50 pounds") is a weight.
Percentages: `%`, "percent", "per cent", "pct", "p.c.", "Prozent", "prozentig", "pour cent",
"por ciento", "por cien", "por cento", "per cento", "percento", "procent"; "pc" (percent or pieces)
and a range of percentages are reported.
Dates add "12-Jan-2027", "12/Jan/2027", "2027/01/12", "1/25/2027" (month first only when the
second number is above 12), "1° gennaio", "January the 12th", "Jan 12 '27", "12 Jänner", and a day
and month without a year ("12.01.", "12/01", "24.12") after a date preposition, unless a percent
sign, a currency, a unit word or a multiplier follows ("reduced by 1.1 %", "by 24.12 EUR", "from
24.12 kg" are no dates). A month name and a digit split by one line break or a colon ("5\nJan",
"January:5") are read or reported. "12 Dec" and "12 Mar" are
dates; out, set, ago and lower-case "may" count only with a year, a dot or a date preposition
before the number ("by 5 may" is a date, "Order 5 may be delayed" is not). Any other number or
number word beside a month name ("January 2027", "12 Jan 27", "twelfth of January", "12-14
January") is `unreadable_date`; so are an ordinal word in the seven languages beside a month
("am zwölften Januar"), a year in brackets after a day and month ("12 January (2028)"), a gap of
punctuation, brackets, dashes, bars or one line break between a month and a digit, and a partial
date ("05.2027", "January 2027", "Q1 2027") in a unit with a date preposition or commitment term.
A time after a day and month ("12 April 14:00") is a time. The findings `unreadable_amount` and `unreadable_date` (detail
names the kind, never the text) are code findings of the drafter (one redraft, then
`human_review`), of the unverified-sender check, and a 422 of the decision API. Cost: linear; 80,000
characters of adversarial repeats take well under a second (pinned as a ratio between sizes).
Every recorded body and drafter paragraph reads exactly as before and none has a finding, so no
recorded outcome or replay changes.
Accepted false alarms (safe direction, lead rulings): "A one dollar note" and "Two pound samples"
(`unreadable_amount`); "Cartons 09.01.21" (a date); "Your 12 mar resistant tables" (a date);
"50 pc" (`unreadable_amount`, percent or pieces); "EUR, 960 cartons" and "Fees in USD, 30 days"
(`unreadable_amount`: only a full stop starts a new sentence); round 3: "We refund in EUR 30 days
after receipt" (a commitment term, so no count); a digit before a plural amount word ("We
received 3 payments of EUR 320.00"); a number with no count noun in a refund sentence ("We
refund the 12 damaged ones"); "no 960" without a dot is no label. Measured on the 204 recorded
texts (0 findings) and the 280 published KB sentences (0 findings).
Known limits: relative dates ("next Tuesday", "tomorrow", "week 3"); an amount written in words in
a sentence without any money token, amount word or commitment term ("we send nine hundred and
sixty"); currency words, number words and month names outside the seven reply languages ("öre",
"złoty", "maj"); misspelt currency, number or month words; look-alike letters of another script
in a currency or month word; a bare number directly after an identifier label is taken as that
identifier ("We refund order 960", "The refund for invoice 960 is approved", "credit no. 960");
a count noun followed by a phrase that is not one amount noun ("960 pieces of silver").
**Send gate (M6.3, §4.1b):** a draft that passed `guard_output` is sent only by
`agent.send_policy.decide_send` (code, no model): `injection_suspected` on the ticket or the run
never sends at any autonomy level (change E), an unverified sender's draft never sends (change
A), replies go to the verified address only (never Reply-To), at most 3 automatic replies to one
address in 24 h (features/01), the HUMAN latch stops automatic replies on the ticket, and a
taken-over or escalated ticket gets none. The SMTP adapter refuses a CR/LF in any header value
or address before connecting; its errors carry the exception class only.

## 9. Security
- Prompts: system prompt fixed; untrusted content wrapped in `<untrusted_email>` /
  `<retrieved_document>` tags with an instruction hierarchy note; tool args validated
  against fetched records (e.g. refund amount must equal verdict amount).
- AuthN/Z: RBAC roles `specialist, supervisor, finance, compliance, admin`; row-level
  checks in API; CSRF-safe cookie auth for console; rate limits on public endpoints.
  Before M7 (M5.4a): approvers authenticate with personal access tokens
  (`Authorization: Bearer hlpat_<43 base64url chars>`, stored as SHA-256 only, at most 30 days,
  revocable, issued once by `scripts/users.py`, audited in `app.pat_audit`); every failure is
  one 401 before routing and before body validation on `/v1/approvals*` and `/v1/tickets*`
  (`api.auth.PatAuthMiddleware`); roles are read from `app.users` on every request; tokens,
  headers and digests are never logged (a structlog processor also redacts `hlpat_` and JWT
  shapes, after exception formatting).
- Approval signing key (M5.4d, m5b-plan §9): readable by the api only (single read-only file
  mount, the api runs as the host uid/gid in dev); the api refuses to start without a valid key;
  the worker refuses to start when `APPROVAL_SIGNING_KEY_FILE` is set; only
  `api.approvals.minting` signs (static tests); commerce-mcp sees only the JWKS. The API engine
  uses `hide_parameters=True`; minting failures raise `MintFailed` without the original
  exception.
- Webhooks: provider signature verification + replay window 5 min. Email (M3.1): generic
  adapter, HMAC-SHA256 over `timestamp + "." + body` with `EMAIL_WEBHOOK_SECRET`, constant-time
  compare, ±300 s; refused requests touch neither storage nor the database; the API refuses to
  start when the secret is unset, empty or shorter than 32 bytes (no default anywhere); the
  webhook never marks a sender as verified (`contracts/rest-api.md` "Inbound email webhook").
- Secrets: never in images; least-privilege DB roles (`app`, `mcp` (schema owner, migrations
  only), `mcp_app` (commerce-mcp runtime: DML grants of mcp migration m0003 and SELECT on the
  one view `app.ticket_photo_evidence` (app migration 0003) only, cannot alter the audit), `app_worker` (worker runtime, M5.1a: owns schema `lg_checkpoints`
  and nothing in `app`; explicit grants of app migrations 0005 and 0006), `app_api` (api runtime
  from M5.4a: the explicit grants of migration 0006 only, m5b-plan §2.8; no access to
  `lg_checkpoints`, leases or node effects), `logistics`, `odoo`,
  `readonly_eval`); Odoo API key
  only in commerce-mcp; Odoo web UI not exposed publicly (admin via SSH tunnel or Caddy basic auth).
- Supply chain: `uv lock`, `pnpm` lockfile, Dependabot, `pip-audit`, Trivy image scan in CI.

## 10. Data model (agent DB, schema `app`)
- `buyers_cache` (optional read model), `tickets` (id, ticket_no, status, status_reason, priority,
  buyer_id, contact_id, language, primary_intent, assignee_id, autonomy_snapshot, flags,
  created_at, updated_at, sla_due_at) — M3.5 (migration 0002): `ticket_no` comes from the
  sequence `app.ticket_no_seq` (starts at 100001; reference `HL-#<ticket_no>`), `flags` is a
  JSONB list, CHECK on `status`; a DB trigger makes `buyer_id` immutable once set (NULL →
  value once, by the first verified message; changelog v1.1.5)
- `messages` (id, ticket_id, direction, channel, message_id UNIQUE, in_reply_to, references,
  from_addr, to_addrs, subject, headers, body_text, body_en, language, raw_uri, raw_sha256,
  auth_results, sender_verified, contact_id, buyer_id, classification, received_at,
  processed_at) — `sender_verified` (default false), `contact_id`, `buyer_id` are per message,
  never inherited from the ticket, written by `identify_sender` (M3.3) together with
  `auth_results` = `{address, verified, reasons[], spf_aligned, dkim_aligned,
  matched_contact_id, authserv_id}` (the decision, not the raw header; `matched_contact_id` is
  the contact found for the address, verified or not); `processed_at` is NULL until the worker
  finished the message; CHECK on `direction` (inbound, outbound). M3.2 (normalizer): `body_text` = the full
  original body (quoted history and signature included; the text of an HTML-only mail),
  `language` = ISO 639-1 code of the newest message text, `body_en` = the English working text
  of the newest message only (quotes and signature block stripped, at most 20,000 characters;
  translated when `language` ≠ `en`) — the classification input; NULL when the translation
  failed or was skipped (automatic mail). M3.4: `classification` = the validated
  `Classification` (contracts/agent-state.md) as JSON after the entity validators, no other
  key; NULL when the message was not classified (automatic mail, a run sent to a human before
  `classify`, model unavailable, schema failure); kept for a low-confidence message.
  `tickets.primary_intent` is written once, at the first triage. `tickets.priority` ∈
  `low | normal | high | critical` (NULL before the first accepted classification) and
  `sla_due_at` are written only by node `update_ticket` from an accepted classification
  (§4.1: priority = mapped urgency, only raised; SLA rule per message; owner 2026-12-17)
- `attachments` (id, message_id, filename, mime, size, uri, sha256, extracted_text,
  vision_summary, quarantined, quarantine_reason) — M3.2: `uri` = `s3://<bucket>/attachments/
  <ticket id>/<sha256>`; a quarantined file keeps filename, declared MIME, size and sha256 but
  has no `uri` (its bytes are not stored); `quarantine_reason` ∈ `too_large`, `too_many`,
  `mime_not_allowed`, `content_mismatch`; `vision_summary` = `{category: damage|document|other,
  description (≤ 300 characters)}` for images, `extracted_text` for PDF, DOCX and XLSX files
- view `ticket_photo_evidence` (ticket_id, buyer_id, attachment_id, sha256) — M3.8 (migration
  0003), contract in `contracts/mcp-tools.md` "Photo evidence view": image attachments, not
  quarantined, vision category `damage`, of inbound messages verified for the ticket's buyer.
  Read-only (`mcp_app` holds SELECT only; a join view is not updatable), owner's rights; the
  migration grants `mcp_app` USAGE on schema `app` and SELECT on the view only (no table), and
  fails with "role mcp_app is missing" when the role does not exist. Migration order: pg-bootstrap (`make up`; the CI step before
  `make migrate`) creates the roles first, then the app migrations, then logistics and mcp.
  commerce-mcp counts `DISTINCT sha256` for `_meta.ticket_id` and `_meta.acting_buyer_id` and
  fails closed to 0. A view is not ORM metadata; `alembic check` neither sees nor drops it
- Approvals, users and escalation (M5.4a, migration 0006; M5.4b, migration 0007; columns,
  guards and grants in `m5b-plan.md` §2): `users`, `personal_access_tokens`, `pat_audit`
  (append-only), `approval_requests` (one row per approval round of a message run; worker
  columns inserted by `app_worker`, decision columns updated by `app_api`, guard triggers allow
  only legal transitions), `approval_request_closures` (worker, INSERT only), `approval_decisions`
  (API, append-only; 0007 adds `replaces_decision_id` for a replacement key),
  `approval_tokens` (minted tokens; no index or constraint on `token`; the worker reads them
  only through the security-barrier view `approval_tokens_ready`, which filters
  `expires_at > now()`; tokens expire 900 s after minting, and the api purges the row within
  about a minute after expiry (the 60 s purge task, or the next approvals request), longer while
  the api is down), view
  `approval_status` (effective status), `approval_sla_actions`, `notifications`,
  `outbound_messages` (holding replies; one per ticket), `ticket_takeovers` (append-only),
  `case_files`, `ticket_watchers`; `tickets.escalated_to`, `messages.sweep_count`. Postgres
  logging (compose): `log_error_verbosity=terse`, `log_min_error_statement=panic`,
  `log_parameter_max_length(_on_error)=0`, `log_statement=none`, `log_min_duration_statement=-1`
  — no row value or bind parameter (e.g. a token) reaches the server log.
- `reply_drafts` (M6.1, migration 0008): id, ticket_id → tickets, message_id → messages,
  version ≥ 1 (unique per message), kind (`reply` | `clarifying_question` | `decline`), status
  (`ready` | `held` | `approved` | `superseded` | `sent`), language, subject, body_text,
  paragraphs (JSON, the model's paragraphs with their citations), commitments (JSON), author
  (`agent` or `user:<uuid>`), edited_by → users (null for the agent), created_at. Written by
  the worker (`draft_reply`, `send_gate`) and by the API (an approver's edited text); grants
  SELECT, INSERT and UPDATE(status) to `app_api` and `app_worker`, nothing to PUBLIC. 0008 also
  adds `outbound_messages.draft_id` → reply_drafts and kind `reply` (beside `holding_reply`),
  and the notification kind `document_followup`.
  M6 gate 3 (migration 0012, ruling R4): `evidence_snapshot` (JSONB, nullable, no default): the
  `NumberEvidence` of the run that wrote the draft (§8), written by code in the same insert;
  an approver's version carries a copy of its agent draft's. Version 2 (evidence rule v2, S3)
  carries the message id and is refused for another message. It holds buyer data (identifiers and
  goods phrases from the buyer's messages, values of tool results), so it has the retention of the draft
  row it belongs to; it is never shown to a model and never logged. No new grant: the table grants
  cover SELECT and INSERT, and no role has UPDATE on it. NULL marks a draft written before 0012
  (§8 says what each call site does with it). The upgrade writes no row; the downgrade drops only
  the column.
  M6.2b (migration 0009): `findings` jsonb not null default `[]`, the output guard's findings
  on that version ([{check, detail, source: `code` | `guard`}]; [] when its pass was clean; an
  approver's version carries the advisory Haiku findings, written with the row by the API).
  `app_worker` also gets UPDATE(findings) (`guard_output` writes them after its pass).
  M6.3 (migration 0010): the partial unique index `uq_outbound_messages_reply_draft` on
  `outbound_messages (draft_id) WHERE kind = 'reply'` (a draft is claimed once: claim before
  send) and the notification kind `human_requested` (the HUMAN latch, `pool:specialist`). No
  new column, no grant. M6.5a (migration 0011): the notification kind `handoff` (a draft's
  handoff to `pool:specialist`); constraint only, no column, no grant, no row changed. A sent reply is also an `app.messages` row of direction `outbound`
  (Message-ID returned by the adapter; `processed_at` set) so the buyer's answer threads.
- `ticket_events` (append-only audit: id, ticket_id, type, actor, payload, policy_version,
  trace_id, at) — DB triggers block UPDATE/DELETE (row) and TRUNCATE (statement), M3.5
- `kb_documents` (id, doc_id, version, title, status draft|published|superseded, effective_from,
  effective_to, lang, tags text[], content_sha256 of the source file, created_at, updated_at) —
  M4.2b (migration 0004): unique (doc_id, version); a partial unique index allows one
  `published` version per doc_id; superseded versions stay stored with their chunks (the
  validity filter is in each search branch, §6)
- `kb_chunks` (id, document_id → kb_documents ON DELETE CASCADE, chunk_id
  `<doc_id>:<version>:<ordinal>` unique, ordinal, section_path text[], heading, context_header,
  content = header + section text, token_estimate, content_sha256, embedding vector(1024),
  embedding_model, tsv tsvector generated and stored as `to_tsvector('english', content) ||
  to_tsvector('simple', content)`) — unique (document_id, ordinal); HNSW index
  (`vector_cosine_ops`) on embedding, GIN index on tsv. The extension `vector` is created by
  the database init script as the superuser (role `app` may not create it); migration 0004
  stops with a clear message when it is missing. `alembic check` compares the vector width and
  all four indexes; it does not compare the text of the generated-column expression
- `autonomy_settings`, `users`, `roles`, `eval_runs`, `feedback` (thumbs + reason on drafts)
- `ticket_run_leases` (ticket_id PK → tickets, message_id → messages, holder, fence bigint,
  expires_at, acquired_at) — M5.1a (migration 0005): the fenced per-ticket run lease (owner
  ruling B, changelog v1.1.15): `fence` grows on every takeover; every node-effect transaction
  checks holder and fence and writes nothing when the lease was lost; the lease lasts 5 min,
  longer than the model timeout plus the tool timeout
- `graph_node_effects` (message_id → messages, node, seq int, update jsonb, created_at; PK
  (message_id, node, seq)) — M5.1a (migration 0005): a node's effect is recorded once; a node
  replayed after a crash finds it instead of applying it again
- Role `app_worker` (M5.1a; created by pg-bootstrap, password `APP_WORKER_DB_PASSWORD`): the
  worker's runtime role. It owns nothing in `app` (no DDL, no TRUNCATE). Migration 0005 grants
  USAGE on `app`; SELECT/INSERT/UPDATE on tickets, messages, attachments; SELECT/INSERT on
  `ticket_events` (append-only) and `graph_node_effects`; SELECT/INSERT/UPDATE/DELETE on
  `ticket_run_leases`; SELECT on the KB tables; USAGE/SELECT on the two sequences; and, as
  default privileges of the migrating role, SELECT/INSERT/UPDATE on later tables and
  USAGE/SELECT on later sequences (a later migration revokes what a new table must not allow).
  M5.4a (migration 0006): those default privileges are revoked; every grant is explicit per
  migration; the worker's UPDATE on `tickets` is limited to the columns it writes (never
  `assignee_id`).
  Gate fix 1 (F3): the compose `worker` service connects as `app_worker` for its app tables too
  (`DATABASE_URL=postgresql+asyncpg://app_worker:...`, the same role and password as
  `CHECKPOINT_DATABASE_URL`); the api keeps `app` (until M5.4a: since then the compose api
  connects as `app_api`). Checked on the dev database: the grants of
  0005 cover every table and sequence the worker writes (tickets, messages, attachments,
  ticket_events, ticket_run_leases, graph_node_effects; `ticket_no_seq`,
  `ticket_events_id_seq`), so no new migration was needed. The host-side `DATABASE_URL` of
  `.env` stays `app` (the api, scripts and tests).
- **LangGraph checkpoints, schema `lg_checkpoints`** (tables `checkpoints`, `checkpoint_blobs`,
  `checkpoint_writes`, `checkpoint_migrations`, created by `AsyncPostgresSaver.setup()` through
  `scripts/checkpoints_setup.py`, idempotent, from `make migrate`). Owner ruling C (2026-12-18):
  "Checkpoints hold email text and tool results. Schema lg_checkpoints is readable and writable
  by the worker role only; mcp_app has no access (test)." pg-bootstrap creates the schema with
  `AUTHORIZATION app_worker` and revokes it from PUBLIC; `app`, `mcp_app` and every other role
  have no USAGE and no CREATE on it (integration test). Only the worker gets
  `CHECKPOINT_DATABASE_URL`; the api never does.
  **What a checkpoint contains:** the graph state of a run (contracts/agent-state.md): ticket and
  message ids, the sender identity of the run (verified flag, contact and buyer ids), flags,
  the classification, subtasks, the working text of the buyer messages included in model
  context (email text), tool results, retrieved KB chunks, proposed actions and policy/risk
  verdicts, plus LangGraph's pending writes and channel versions.
  **The approval token is never in a checkpoint**: from M5b the resume value carries only the
  approval id; the token is minted by the API, sent to commerce-mcp and never written to graph
  state.

Schema `mcp` (owned by role `mcp`, which runs its own Alembic env
`services/commerce-mcp/migrations` via `MCP_MIGRATE_DATABASE_URL`; commerce-mcp connects as
`mcp_app` via `MCP_DATABASE_URL` with USAGE on the schema, SELECT/INSERT/UPDATE on
`idempotency_keys`, SELECT/INSERT on the other three tables + the audit's identity sequence,
nothing else — M2 gate G12, migration m0003):
`idempotency_keys` (key PK, tool, payload_hash, status pending|completed|failed (m0004:
failed = the ERP refused the write definitively; reserves nothing; re-armable with the same
payload, round 2 R6), result jsonb, created_at, completed_at, decision, buyer_id, amount_minor,
currency — a pending or completed `auto_approve` row reserves its amount against the buyer's
30-day cap from begin_write on, G4; completion only from pending, R7), `approval_token_uses` (jti PK, apr_id, idempotency_key, used_at),
`write_audit` (append-only, trigger refuses UPDATE/DELETE/TRUNCATE: id, at, tool, tier,
acting_buyer_id, ticket_id, idempotency_key, entity_type, entity_id, outcome ("ok" or the error
type), error_type, decision, policy_id, policy_version, rule_ids, approvers, jti, apr_id,
amount_minor, currency, recovered, reason_code (m0004: the request's reason code, e.g.
`cancellation_settlement`, round 2 R2); written in the same transaction as the completion, G5; the
per-buyer auto-approved 30-day total sums the `auto_approve` idempotency rows and the ok
`auto_approve` audit rows of other keys, once per key),
`claim_evidence` (claim_id, uri, created_at; PK both) — evidence URIs of a claim (traceability
only; never counted as photo evidence — that is the view `app.ticket_photo_evidence`, M3.8).
Money tools first take the per-buyer lock (entity `("buyer", buyer_id)`), then the entity lock.
The per-entity write lock is a session-level advisory lock on `(hashtext('mcp:'||entity_type),
hashtext(entity_id))`, held across the ERP call; round 2 R4: the buyer and order locks of one
write share ONE dedicated connection from a separate lock engine (not the store's pool), taken
with `pg_try_advisory_lock` and backoff; a write waits at most `lock_wait` (10 s) in total for all
its locks (one budget, the deadline lives on the lock session), then `Conflict` "busy"
(retryable). Lock invariant (round 3 + owner, delta gate): no await on a lock connection is
unbounded — slot, connect, try-lock, commit, the close between retries and nested attempts run
under what is left of the budget (the lock engine also has a connect timeout); unlock, commit and
close after the write under `LOCK_RELEASE_TIMEOUT` (2 s per lock). An expired bound terminates the
raw asyncpg connection and frees the slot: our code gives up within `lock_wait` +
`LOCK_GIVE_UP_MARGIN` (0.5 s); after the write its result stands. Measured once with a TCP proxy
in front of Postgres (owner, 2026-12-16; not asserted by an automated test): a stall during
try-lock, commit or the nested order lock gives "busy" at lock_wait plus up to about 2 s (10 s →
about 12 s; `LOCK_DRIVER_GRACE`, SQLAlchemy's graceful close on cancellation runs before our
terminate); a stalled unlock returns the result up to about 2 s after `LOCK_RELEASE_TIMEOUT`; the
close between retries and the final close hold their limits. Cutting the connection releases the
advisory lock only when the server notices the closed socket (in a network partition: the
server's TCP keepalive settings). M9.5 makes the bound exact.
commerce-mcp refuses to start when `MCP_DATABASE_URL`'s role owns schema `mcp` (R10).
`mcp.idempotency_keys` dedupes tool calls and records pending/completed; the Odoo ledger
`harborline.idempotency.log` is the source of truth for whether an ERP write was applied (no
shared transaction; `contracts/erp-integration.md` §11).
Schema `logistics` (owned by logistics-mock): `shipments, equipment, events`.
Odoo keeps its own database `odoo` on the same Postgres server; see `contracts/erp-integration.md`.

## 11. Observability
- Spans: `ticket.run` (root) → node spans → `gen_ai.*` LLM spans (model, tokens, cost) →
  `retrieval.*` → `mcp.tool_call` (tool, tier, idempotency_key, outcome).
- Langfuse: traces, prompt versions, datasets, online scores (guard failures, human edit
  distance of approved drafts, thumbs).
- Metrics: tickets by status/intent, auto-resolution rate, approval latency, guard failure
  rate, escalation rate, cost/ticket, model error rate, queue depth.
- Grafana dashboards provisioned from `infra/grafana/`.
- Spans of write calls (when tool spans arrive, M8.2; m5b-plan §9 N6) record tool name,
  idempotency key, outcome and ids only, never the arguments, `_meta` or an approval token.

## 12. Deployment
- **Local**: `make up` → compose profile `dev` (postgres, valkey, minio, mailpit, tei,
  langfuse stack, odoo, logistics-mock, commerce-mcp, api, worker, console). TEI can run
  CPU-only; GPU profile optional. `make up-lite` skips Odoo and uses `FakeErpAdapter`.
  commerce-mcp (M5.2a, §2.1) runs in compose with the fake ERP on `127.0.0.1:${MCP_PORT}`
  (container 8080, healthcheck `/healthz`, role `mcp_app`, JWKS-only and `data/build` read-only
  mounts, its own settings class `commerce_mcp.settings.McpSettings` with no app or Valkey
  credentials). With `ERP_ADAPTER=odoo` (owner decision 2026-12-19, §2.1) it runs as the host
  uid/gid with the 0600 Odoo key file mounted read-only alone and reaches Odoo at
  `MCP_ODOO_URL` (default `http://odoo:8069`); `make up` waits for Odoo healthy, `make up-lite`
  (no Odoo) starts it without waiting and is meant for `ERP_ADAPTER=fake`. Api and worker run
  `MODEL_MODE=replay` by default; the worker mounts the cassettes and the price table
  read-only (§2.1). On a fresh volume `make migrate` must run before `make up --wait` can
  complete. M5b: the api connects as `app_api`, runs as the host uid/gid and mounts only the
  approval signing key (one read-only file); the worker mounts no `.secrets` path; the worker
  registers the crons `approval_sla` (every minute) and `sweeper` (every 5 min), both off unless
  `APPROVAL_SLA_CRON_ENABLED` / `SWEEPER_ENABLED` is true (default false: a running dev worker
  would act on test rows).
- **Memory budget**: Odoo + its workers ≈ 1–2 GB; full stack fits in 8 GB (16 GB comfortable).
- **Prod (single VM)**: compose profile `prod` behind Caddy with TLS; managed Postgres
  optional; Langfuse either self-hosted on the same VM (≥ 8 GB RAM total with Odoo; 16 GB
  recommended) or Langfuse Cloud to save memory. Odoo restored from the seed dump on first deploy.
- **CI** (`ci.yml`): lint, typecheck, unit, BDD deterministic, alembic check, build images,
  Trivy scan, eval smoke (30 golden tickets with fake model replay).
- **Live runs are on demand** (owner decision 2026-12-16, changelog v1.1.5; was a nightly
  `nightly-live.yml`): `make test-live SUITE=<suite>` records the eval suites through
  `python -m evals.run --record` against real models (the `@live` BDD scenario replays what a
  suite recorded; no BDD step calls a model)
  behind the committed cost ledger (`evals/ledger/`; project cap USD 20 for M3–M9); no CI or
  scheduled job calls a real model. `make check`/CI replay the committed cassettes
  (`evals/cassettes/`, keyed by model + request hash); a cassette miss fails the test.
  Deployment is local only until the project is finished (same decision).
- **Cassette and ledger mechanics (M3.7; `agent.llm.{prices,ledger,cassette,live}`, `evals/run.py`).**
  - *Key.* SHA-256 over the canonical JSON (sorted keys) of model id, messages (role, content
    with image bytes, tool calls), the structured-output JSON schema and the params
    (`max_tokens`). Any change to one of them is a different key, i.e. a miss. A tool-bound
    request (M5.2 part 2b, `CassetteChatModel.bind_tools(tools, tool_choice=...)`, used by
    `sop_gather`) adds the tool definitions (OpenAI function form, in their order) and the tool
    choice to the params; a request without tools hashes exactly as before. A thinking-off
    variant (SOP dev tuning 2, `agent.llm.router.thinking_off_variant`) whose `thinking` field
    differs from the role's default (claude-sonnet-5-5: "between_tools" against no field) adds
    that field to the params, so answers of the two forms never mix; where the forms are equal
    (claude-haiku-5-5 on "fast": "disabled") the request, key and model are the same.
  - *Files.* `evals/cassettes/<model>/<key>.json` (pretty, sorted keys): `key`, `model`,
    `recorded_at`, `suite`, `case_ids`, `response{content, structured, usage}` (+ `tool_calls`
    [{name, args, id}] only when the answer called tools, so older cassettes keep their bytes).
    The request (tool definitions included) is not stored; the reservation counts the bytes of
    the bound definitions as input tokens. `save` refuses an entry in which a credential pattern is found.
    `evals/ledger/prices.yaml`: per model four prices (USD per million tokens, quoted strings),
    `source_url`, `checked`. `evals/ledger/ledger.jsonl`: append-only JSON Lines, sorted keys,
    integers only (micro-USD, 1 USD = 1,000,000; costs are rounded up). `evals/reports/*.md`
    are committed.
  - *Record, per missing cassette.* `reserve` checks in this order and writes nothing on a
    refusal: model not in the price table → more than 20,000 input tokens → run cap → phase
    cap → project cap (a cap is passed when spent + worst case > cap). The `reservation` line
    (worst case = input estimate at the input price + `max_tokens` at the output price; the
    estimate is one token per UTF-8 byte of text and schema, 64 per message, 4,784 per image)
    is flushed and fsynced before the call; the `usage` line (actual tokens × price) follows
    the call, then the cassette is written. A call that raises after its reservation (SOP dev
    tuning 2, agent decision 2026-12-20) is closed by a `failure` line instead (`Ledger.fail`:
    `{type: failure, id, run_id, phase, suite, case_id, model, at, cost_micro_usd: <the
    reserved worst case>, error: <exception type name only, never a message>}`), the exception
    propagates and no cassette is written (a later identical call is a miss again). Billing of
    rejected requests is not stated by Anthropic (researcher 2026-12-20), so a failure line's
    cost COUNTS AS SPENT in every total and cap check. Each reservation has exactly one closing
    line (usage or failure); a closing line without a reservation, a second one, a failure
    whose cost is not the reserved cost or whose `error` is not a string is a corrupt file. The
    13 reservations of sonnet run `20261220T064941Z-037614` (recorded before the failure path
    existed) were closed by `scripts/ledger_close_failed_run.py` (USD 0.241736, under the run
    cap). Totals are always computed from the file under a file lock; a reservation without a
    closing line counts at its worst case; a corrupt line (not JSON, not an object, unknown
    `type`, missing field, non-integer number) is an error naming the line.
  - *Caps.* `Caps()` in code: USD 0.25 per run, a cap per phase, USD 20 for the project. Phase
    caps (`Caps.phase_micro_usd`, a read-only mapping whose keys equal `KNOWN_PHASES`): M5
    USD 3.00 (task M5.0, changelog v1.1.15); M3, M4, M6 and M8 USD 1.00 (M6 is raised later by
    its own reviewed change). `reserve` checks the cap of the ledger's own phase. No flag and no
    environment variable changes a cap.
  - *Phase.* The ledger phase of a recording run is the code constant
    `agent.llm.ledger.CURRENT_PHASE`, re-exported as `evals.run.CURRENT_PHASE` (one source of
    truth; `"M5"` since task M5.0; `"M4"` from M4.0; `"M3"` before); there is no `--phase` option and no environment
    variable. Phases are the closed set `agent.llm.ledger.KNOWN_PHASES` (`M3, M4, M5, M6, M8`):
    `Ledger(phase=...)` refuses any other name before it touches the file, and a file line
    with another phase is an error naming the line, so a made-up phase cannot start from an
    empty phase total. Changing the phase or a cap is a code change the owner reviews.
  - *Replay.* A missing cassette raises `CassetteMiss` (model, key, suite, case, and
    `make test-live SUITE=<suite>`); never a skip, never a call.
  - *Exit codes of `python -m evals.run`.* 0 green (also: no suite registered) · 1 failures or
    cassette misses · 2 usage (unknown suite; `make test-live` without `SUITE`) ·
    3 `ANTHROPIC_API_KEY` missing (`LiveKeyMissing`) · 4 budget refused.
  - *Worker start-up (M5.1b).* `on_startup` refuses to start without
    `CHECKPOINT_DATABASE_URL`; it opens a psycopg `AsyncConnectionPool` on that DSN (role
    `app_worker`; `options=-csearch_path=lg_checkpoints`, autocommit, `prepare_threshold=0`,
    `dict_row`) and gives the pipeline an `AsyncPostgresSaver` on it (the tables come from
    `make migrate`; the worker never runs `setup()`); `on_shutdown` closes the pool. Ticket,
    message, lease and node-effect rows go through the SQLAlchemy engine of `DATABASE_URL`
    (role `app`; unchanged in M5.1b).
  - *Worker.* `build_runtime_router`: `MODEL_MODE=replay` binds replay-only cassette models
    from `CASSETTE_DIR` and refuses to start when that directory does not exist (the worker
    image does not contain `evals/`; the dev compose file mounts `evals/cassettes` read-only,
    §2.1). A cassette miss raises `CassetteMiss` (an `Unavailable`): the step takes its
    `model_unavailable` path once.
  - *Runtime live mode* (M5.0b, owner ruling A, changelog v1.1.15). `MODEL_MODE=live` refuses
    to start (`RuntimeError`) unless `RUNTIME_LIVE_MODELS=true`, unless `RUNTIME_LEDGER_PATH` is
    set, and when that path is the committed eval ledger `evals/ledger/ledger.jsonl`; it needs
    the price table at `PRICE_TABLE_PATH` (`Settings.price_table_path`, default the committed
    `evals/ledger/prices.yaml`) and the committed eval ledger as baseline, which no container
    mounts in M5 (live mode is not used in containers). Each
    role is a `MeteredChatModel` (`agent.llm.metered`) around the `agent.llm.live` client: one
    reservation (the cassette module's `reserve_call`: input estimate + `max_tokens` output)
    before the call and one usage line (`settle_call`) after it, or a failure line when the
    call raises (counted as spent), under suite `runtime`, the
    case id of `case_context` (`-` outside one), phase `CURRENT_PHASE`, one run id per router
    (`runtime-<UTC>-<hex>`), `Caps()` (so USD 0.25 per worker process run, the phase cap and the
    project cap of that ledger file). A refused reservation raises `BudgetRefused` before the
    inner call; nothing is cached and no cassette is written. With `RUNTIME_LIVE_MODELS=false`
    (default) and a key present, `unavailable` and `replay` send nothing (tested). A per-day
    runtime spend cap comes before any public deployment (M8.1 note).
    Runtime spend shares the phase and project caps with the committed eval ledger: the runtime
    `Ledger` reads `evals/ledger/ledger.jsonl` as a read-only `baseline` (same strict parser,
    shared lock, never written; missing or corrupt fails closed) counted toward the phase and
    project totals, never the run total, so the run cap counts per worker process.
- **Release** (`release.yml`): tag → push images to GHCR → SSH deploy (`docker compose pull
  && up -d`) → run migrations → smoke test → rollback on failure.
- Migrations: Alembic for app/mcp/logistics; Odoo addon upgrades via `odoo-bin -u harborline_trade`; checkpointer `setup()` idempotent; deploy refuses if
  pending approvals reference removed nodes (§4.6).

## 13. Configuration (env)
`DATABASE_URL, VALKEY_URL, S3_* (S3_ENDPOINT_URL, S3_BUCKET, S3_ACCESS_KEY, S3_SECRET_KEY, S3_REGION=us-east-1), ANTHROPIC_API_KEY (placed by the owner; read through `common.config` by `make test-live` and, only with RUNTIME_LIVE_MODELS=true and MODEL_MODE=live, by a service; never in compose), MODEL_MODE=unavailable|replay|live (default `unavailable`; compose api and worker pass `${MODEL_MODE:-replay}`; `live` refuses to start without RUNTIME_LIVE_MODELS=true and RUNTIME_LEDGER_PATH), RUNTIME_LIVE_MODELS=false (explicit opt-in to runtime live calls; compose api and worker pass `${RUNTIME_LIVE_MODELS:-false}`), RUNTIME_LEDGER_PATH (runtime cost ledger of MODEL_MODE=live; no default; never `evals/ledger/ledger.jsonl`), CASSETTE_DIR=evals/cassettes (replay only; compose worker: read-only mount), PRICE_TABLE_PATH=evals/ledger/prices.yaml (cost-ledger price table; compose worker: read-only single-file mount), FALLBACK_PROVIDER, FALLBACK_API_KEY,
MODEL_REASONING=claude-sonnet-5-5, MODEL_FAST=claude-haiku-5-5, TEI_EMBED_URL, TEI_RERANK_URL (TEI base URLs; unset by default, `make kb-ingest` refuses to run without TEI_EMBED_URL), EMBEDDING_MODEL=BAAI/bge-m3, RERANK_MODEL=BAAI/bge-reranker-v2-m3,
MCP_URL (worker: full URL of commerce-mcp's `/mcp`; compose worker `http://commerce-mcp:8080/mcp`; unset → the worker starts and every lookup is `Unavailable`), MCP_SERVICE_TOKEN (commerce-mcp and worker only, generated by `make env`, never the api), MCP_PORT (host port of commerce-mcp, default 18090), MCP_ALLOWED_HOSTS (mcp only), ERP_ADAPTER=odoo|fake, ERP_FAKE_SEED_DIR, ODOO_URL (host-side), MCP_ODOO_URL (commerce-mcp container, default `http://odoo:8069`; ODOO_URL is the fallback on the host), ODOO_DB, ODOO_API_KEY_FILE (mcp only; the 0600 key file, mounted read-only alone), HOST_UID/HOST_GID (dev compose: the user commerce-mcp runs as; written by `make env`, never 0),
LOGISTICS_URL (a filtered `GET /v2/events` reads only the selected shipments, looked up in SQL by B/L, booking or container; one events request per `get_order`), LOGISTICS_ENABLE_SIM_ADVANCE (logistics-mock only, default false),
APPROVAL_SIGNING_KEY_FILE (Ed25519 PKCS8 PEM, api only; the api refuses to start without a valid key, the worker refuses to start when it is set),
APP_API_DB_PASSWORD (pg-bootstrap; role `app_api`), API_DATABASE_URL (host-side tools and tests acting as the api; never the worker or commerce-mcp),
APPROVAL_SLA_CRON_ENABLED=false, SWEEPER_ENABLED=false (worker only; sweeper thresholds are code constants of `worker.sweeper`: 10 min, 3 rounds, resume after 2 min),
APPROVAL_VERIFY_KEYS_FILE (JWKS, mcp only), MCP_DATABASE_URL (runtime role `mcp_app`, mcp only; required by `commerce_mcp.settings.McpSettings`, the only settings commerce-mcp reads),
MCP_MIGRATE_DATABASE_URL (schema owner `mcp`, alembic only), APP_WORKER_DB_PASSWORD (pg-bootstrap),
CHECKPOINT_DATABASE_URL (worker only: role `app_worker`, plain `postgresql://` for psycopg; LangGraph checkpoints in schema `lg_checkpoints`; unset → no checkpointer), MCP_AUTO_EXECUTE_ACTIONS (mcp only,
default empty), AGENT_AUTO_EXECUTE_ACTIONS (worker only, default empty; M6.1c), LANGFUSE_*, OTEL_EXPORTER_OTLP_ENDPOINT, EMAIL_PROVIDER,
EMAIL_WEBHOOK_SECRET (required, ≥ 32 bytes, no default; the API refuses to start without it),
EMAIL_AUTHSERV_ID=mx.harborline.example (the only authserv-id whose `Authentication-Results` are trusted, §8), EMAIL_MAX_BODY_BYTES (default 60 MiB), SMTP_HOST / SMTP_PORT (default 1025) / SMTP_FROM (default support@harborline.example; M6.3: the worker's SMTP relay, unset host → every send refused; no credentials), BUSINESS_TZ=Asia/Shanghai (time zone of the SLA calendar: `common.time.calendar_from_settings` → `GraphDeps.calendar`; hours 09–18 Mon–Fri and no holidays are code defaults), BUDGET_USD_PER_TICKET=0.50`.

**Demo clock (M6.4, lead ruling; exists only for the demo set).** `HARBORLINE_FIXED_NOW` (ISO-8601 with an offset; empty = unset; a naive value is refused) is read by `common.config.Settings.fixed_now` (api, worker) and `commerce_mcp.settings.McpSettings.fixed_now` (commerce-mcp). One factory, `common.clock.resolve_clock(fixed_now, *, model_mode, erp_adapter)`: unset → the real UTC clock (`common.time.utcnow`); set → a constant clock, ONLY with `MODEL_MODE=replay` and `ERP_ADAPTER=fake` in api and worker; commerce-mcp has no model (no `MODEL_MODE`, no `model_mode` setting: the isolation pins stand) and passes `model_mode=None`, which keeps only the adapter condition (`ERP_ADAPTER=fake`); the replay condition is enforced by api and worker on the same `make demo` command. Otherwise `Settings` (mode or adapter) and `McpSettings` (adapter) refuse to be built and `api.app.create_app`, `worker.main.on_startup` (before it opens anything) and `commerce_mcp.asgi.build_app` (before any other check) raise `FixedClockRefused`, so a service whose settings skipped validation refuses too. The resolved clock is the service clock: the api's (webhook, PATs, approval-token minting), the worker's (`GraphDeps.clock` and the jobs' `ctx["clock"]`: leases, `processed_at`, SLA cron, sweeper), commerce-mcp's (`Deps.clock`: approval-token validation, policy dates; the mcp store's timestamps; the fake ERP's clock, from which every time of `FakeErpAdapter` now comes: claims, credit notes, refunds, cancellation fees, idempotency log, FX `as_of`). Why all three: a token minted at a fixed api clock is expired at a wall-clock commerce-mcp, and a claim opened at the fake ERP's wall clock is outside the 7-day window of the demo order delivered 2026-12-06. Compose passes `HARBORLINE_FIXED_NOW: ${HARBORLINE_FIXED_NOW:-}` to api, worker and commerce-mcp only (commerce-mcp gets no `MODEL_MODE`); only `make demo` sets it (`2026-12-08T10:00:00Z`, with `MODEL_MODE=replay ERP_ADAPTER=fake`); a later `make up` restores the real clock. Known limit, accepted for the demo: under a constant clock a lease never expires by time and no SLA deadline passes (the sweeper and SLA cron are off by default). `commerce_mcp.asgi.app` is built on first access (module `__getattr__`), so importing `build_app` no longer builds an app from the environment; uvicorn reads `app` at start-up, so every guard of `build_app` still runs before serving.

**Wall clock (M6.4, lead ruling 2026-12-21, after the first live demo recording).** The run clock above is compared with the database's own `now()` in two places, and there a fixed clock meets the real one. A wall clock is used there; it equals the run clock everywhere, except under `HARBORLINE_FIXED_NOW`, where it is the real UTC clock. (a) Approval tokens: `api.approvals.minting.mint_tokens(..., wall_clock=None)`; None (production) → the row's `expires_at` is the JWT `exp`; given → the row's `expires_at` is `wall_clock()` + (exp − iat), the JWT claims stay on the run clock (commerce-mcp validates them on its own fixed clock). `api.app.create_app` passes `common.time.utcnow` only when `settings.fixed_now` is set (through `approval_routes.build_router` and `service.decide`). The view `approval_tokens_ready`, `purge_tokens`, `agent.approvals.read_token` and their `now()` guards are unchanged. (b) The reply rate window: `GraphDeps.wall_clock` (None → the run clock; `GraphDeps.wall_now()`) is the `now` of `send_gate.recent_replies` and the `claimed_at` `send_reply` stamps; the count's SQL is unchanged. `worker.main.start(..., wall_clock=None)` sets the real clock when its settings fix the clock; the demo recorder, which passes the demo clock itself, passes the real clock too. The demo driver signs the webhook with the demo clock (`WebhookPoster(api_url, secret, *, clock)`, read per post; the api's ±300 s window is unchanged) and, before it posts, reads the automatic replies to the demo senders over the real last 24 h (read only) and exits 2 when a sender is already at `RATE_LIMIT` (`evals.demo.driver.rate_limit_problems`). `make demo` builds the images on its first `up`. Demo-only limits, unchanged: the SLA cron (off by default) claims holding replies on the run clock, and its stale-`sending` check compares `claimed_at` with the run clock, so under a fixed clock a reply row claimed on the wall clock is never stale.

**Demo database (M6.4, owner ruling 2026-12-21).** `make demo` runs on its own database, `harborline_demo`, never on the dev database `harborline`, so it does not depend on how often it ran before (the reply rate limit and its refusal check are unchanged; on a fresh demo database the check finds nothing). `scripts/demo_db.py` has three commands. `template` builds `harborline_demo_template` when it is missing or its database comment is not the current fingerprint: as the superuser (`docker compose exec -T postgres psql`) it creates the database (owner `app`, from `template0`), the `vector` extension, the schemas `app`, `logistics`, `mcp` and `lg_checkpoints` with the owners and revokes of `infra/postgres/bootstrap.sql`, and the per-database search paths and CONNECT grants; then, as the host roles with only the database name changed, the three Alembic upgrades, `scripts/checkpoints_setup.py`, the KB ingest of `kb/` (TEI), the demo supervisor (`scripts/users.py create`), and the logistics rows of every order of the four demo buyers from `data/build` (47 orders, 43 shipments: an order's status in `list_orders` comes from its logistics events, so the orders no demo case posts about are loaded too), loaded with `logistics_mock.load.load_dir` and advanced to the simulation clock 2026-12-09T00:00:00Z as `/v1/sim/advance` does. Nothing is read from the dev database. The fingerprint (sha256 of the three migration directories, `kb/`, the `rag` code, `evals/demo/cases.json`, `scripts/users.py`, `scripts/checkpoints_setup.py`, `scripts/demo_db.py` and the seed rows used: the demo buyers' orders, their lines and logistics rows) is written as the template's comment last, so a failed build is rebuilt next time. `reset` removes and recreates `harborline_demo` from the template and applies the search paths and CONNECT grants (a new database copies neither). `run -- CMD` runs a command with every database setting of the host pointed at `harborline_demo` (Valkey database 2), after checking with `select current_database()` over every connection string it hands to the command (DATABASE_URL, API_DATABASE_URL, MCP_DATABASE_URL, MCP_MIGRATE_DATABASE_URL, CHECKPOINT_DATABASE_URL, the checkpointer's plain `postgresql://` string through an async driver, and LOGISTICS_DATABASE_URL; M6 gate round 1, finding 6). Only the two names can be created or removed (`checked_name`, applied inside the one function that removes a database); no role gets the right to create databases; no connection string is printed and a failed step names only the step and the exception type. Compose reads `${HARBORLINE_DB_NAME:-harborline}` in the database URLs of api, worker (both), commerce-mcp and logistics-mock and `${HARBORLINE_VALKEY_DB:-1}` in the Valkey URL of api and worker; only `make demo` sets them, so `make up` is the dev stack again. The driver and the recorder refuse (exit 2) unless `current_database()` is `harborline_demo`; to re-record the demo, run `make test-live SUITE=demo` through `scripts/demo_db.py run --` on the demo stack. MinIO (attachments, bucket `harborline-messages`) and Mailpit are shared with the dev stack: a demo run adds objects and mails there and removes none; the driver reads only the mails sent after its own start. Known: the dev database's logistics rows of three delivered orders of the demo buyers (SO-2026-12591, -12676, -12685) carry ARRI/DISC actual times one day apart from `data/build` advanced today (an older advance seeded the dev database); their statuses and every tool result the demo reads are equal (checked 2026-12-21).
