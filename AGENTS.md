# AGENTS.md — instructions for the coding agent

You are implementing the Harborline Support Agent. The specification is the source of truth.

## Source of truth, in priority order
1. `.specify/memory/constitution.md` (never violate)
2. `features/*.feature` (acceptance criteria — **read-only for you**)
3. `specs/001-support-agent/spec.md` → `plan.md` → `contracts/*`
4. `specs/001-support-agent/tasks.md` (what to do now)

If two sources conflict, stop and report the conflict. Do not guess.

## Working loop (per task)
1. Read the task in `tasks.md` and the scenarios it references.
2. Write/enable the pytest-bdd step definitions for those scenarios first; confirm they fail.
3. Implement the minimum code to make them pass. Add unit tests for pure logic
   (policy engine, money math, state transitions) — property tests where the task says so.
4. Run `make check` (ruff, pyright, pytest -m "not live", alembic check, frontend lint/typecheck).
5. Update `tasks.md` checkboxes only for work that is actually implemented and tested.
6. At the end of a **phase**, stop and print: what was built, which scenarios pass,
   what was deferred, any spec ambiguity found. Wait for the human.

## Hard rules
- Never edit files under `features/`. Never mark a scenario `@skip` to get green.
- ERP tags: scenarios tagged `@deterministic @odoo` run on `FakeErpAdapter` in CI and on the
  real Odoo container in `make test-odoo`; scenarios tagged only `@odoo` run only in
  `make test-odoo` (nightly). `make check` never needs Odoo.
- Never call a real LLM in default test runs. Use the `FakeChatModel` fixtures
  (recorded structured outputs). Real-model tests are tagged `@live` and run on demand
  through `make test-live` behind the cost ledger, never nightly and never in CI;
  `make check` replays committed cassettes.
- Never hardcode secrets. Read config through `packages/common/config.py` (pydantic-settings).
- Money is `int` minor units + ISO-4217 currency. Never `float` for money.
- All timestamps are timezone-aware UTC in storage.
- LangGraph node names are a public contract (pending interrupts reference them).
  Renaming or removing a node requires a migration note in `plan.md §4.6`.
- Any new tool that writes must: declare a risk tier, take an `idempotency_key`,
  be added to an SOP allowlist, and have a feature scenario covering its approval path.
- Never call Odoo from anywhere except `packages/erp_gateway` (used only by commerce-mcp).
  Exception: one-time bootstrap and bulk seeding under `scripts/odoo/` may use `odoo shell`;
  runtime code reaches Odoo only through `packages/erp_gateway` (JSON-2).
  Use JSON-2 (`/json/2/...`); never `/xmlrpc` or `/jsonrpc`. Check field names against
  `contracts/odoo-fields.snapshot.json`, not memory.
- Every `ErpGateway` method must pass the contract suite on both `FakeErpAdapter` and `OdooAdapter`.
- Prompts live in `packages/agent/prompts/*.md` with a version header; never inline long prompts.
- Keep PRs/commits small: one task per commit, message `M<phase>.<task>: <summary>`.
- Tests never use the dev database. Run them with `make test-only` or `make check`; a plain `pytest`
  has no database.
- Test ids are the same in every process (no uuid, time or unsorted set without an `id`); a test
  brings its own rows.
- When a permission rule or safety check refuses a command or an edit, stop that step and report it; never make the same change with another tool.

## Commands (create these in M0)
```
make up          # docker compose up (postgres, valkey, minio, mailpit, langfuse, tei, odoo, logistics-mock)
make up-lite     # same without Odoo; ERP_ADAPTER=fake
make seed        # download datasets → transform → seed Odoo + logistics + KB (then dump snapshot)
make reset-odoo  # restore Odoo from data/snapshots/odoo_seed.dump (< 1 min)
make test-odoo   # ErpGateway contract tests against the real Odoo container
make check       # lint + typecheck + alembic check + tests in parallel; log in .check-logs/, last line PASS or FAIL
make test-only T="tests/<path> -k <name>"   # some tests on their own database, while working
make link-env    # in a second git worktree: use the main worktree's .env (make env/up/demo refuse there)
make test-db-clean   # drop this worktree's test databases, before git worktree remove
make test-live   # on demand only: @live scenarios / cassette recording against real models, behind the cost ledger (needs API keys)
make eval        # offline eval harness → evals/reports/<date>.md
make bench-tau2  # τ²-bench retail adapter run
```

## Style
Python 3.12, uv workspaces, ruff (line 100), pyright strict on `packages/*`,
async everywhere on I/O paths, Pydantic v2 models at every boundary, structlog JSON logs.
Frontend: TypeScript strict, Next.js App Router, shadcn/ui, TanStack Query.
