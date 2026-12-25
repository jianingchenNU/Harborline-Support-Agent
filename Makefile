# Harborline Support Agent — developer entry points (see AGENTS.md "Commands").
SHELL := /bin/bash
.DEFAULT_GOAL := help
UV ?= uv
PYTEST_MARKERS ?= not live and not (odoo and not deterministic)

COMPOSE := docker compose --env-file .env -f infra/compose.dev.yml
# The databases of the test suite: never the dev one (scripts/test_db.py, plan §13).
TEST_DB := $(UV) run --frozen python -m scripts.test_db
# Second Alembic env: logistics-mock (schema `logistics`, role `logistics`).
LOGISTICS_ALEMBIC := $(UV) run --frozen alembic -c services/logistics-mock/alembic.ini
# Third Alembic env: commerce-mcp (schema `mcp`; runs as the owner role `mcp` from
# MCP_MIGRATE_DATABASE_URL; the runtime role `mcp_app` (MCP_DATABASE_URL) gets grants only).
MCP_ALEMBIC := $(UV) run --frozen alembic -c services/commerce-mcp/alembic.ini

.PHONY: test-only test-db-clean link-env dump odoo-fresh help sync lint fmt typecheck test check migrate alembic-check env up up-rag up-obs up-lite down logs ps data odoo-bootstrap odoo-snapshot test-odoo-addon test-odoo seed seed-fixtures reset-odoo hooks eval demo demo-ui demo-live demo-record demo-public demo-public-down demo-public-bundle demo-public-reset kb-ingest kb-cache kb-tune kb-rerank-compare console-install console-check console-audit console-contract console-lock console-types console-types-check

help: ## List targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk -F':.*?## ' '{printf "  %-14s %s\n", $$1, $$2}'

sync: ## Install the locked workspace (dev group included)
	$(UV) sync --frozen

lint: ## ruff lint + format check
	$(UV) run --frozen ruff check .
	$(UV) run --frozen ruff format --check .

fmt: ## Apply ruff formatting and safe fixes
	$(UV) run --frozen ruff check --fix .
	$(UV) run --frozen ruff format .

hooks: ## Install the git pre-commit hook (ruff on staged Python files)
	git config core.hooksPath scripts/git-hooks

typecheck: ## pyright (strict on packages/*)
	$(UV) run --frozen pyright

test: ## Deterministic tests (no live models, no Odoo) in parallel, each worker on its own database (TEST_WORKERS=N)
	$(TEST_DB) pytest $(if $(TEST_WORKERS),--workers $(TEST_WORKERS)) -- -q -m "$(PYTEST_MARKERS)" $(PYTEST_ARGS)

test-only: ## Some tests on their own database, one process: make test-only T="tests/unit/worker -k sla"
	@test -n "$(T)" || { echo "make test-only needs T: make test-only T=tests/<path>" >&2; exit 2; }
	$(TEST_DB) pytest --workers 1 -- -m "$(PYTEST_MARKERS)" $(T)

test-db-clean: ## Drop the test databases of this worktree (before git worktree remove)
	$(TEST_DB) clean

migrate: ## Apply Alembic migrations (schemas app, logistics, mcp), then the LangGraph checkpoint tables (schema lg_checkpoints, as app_worker); run make up first (pg-bootstrap creates the roles, e.g. mcp_app, app_worker)
	$(UV) run --frozen alembic upgrade head
	$(LOGISTICS_ALEMBIC) upgrade head
	$(MCP_ALEMBIC) upgrade head
	$(UV) run --frozen python scripts/checkpoints_setup.py

alembic-check: ## Fail if models and migrations differ (all three Alembic envs, on the test template)
	$(TEST_DB) alembic-check

# The stages are lint, typecheck, alembic-check and test; the dev database is not touched (it is
# migrated by make migrate alone). Log with commit, tree, exit codes and durations: .check-logs/.
check: ## Lint + typecheck + alembic check + tests; the last line says PASS or FAIL
	@$(UV) run --frozen python -m scripts.check

link-env: ## In a second git worktree: use the main worktree's .env (make env and make up refuse there)
	@./scripts/link_env.sh

env: ## Create .env, or append keys new in .env.example (never changes existing lines)
	./scripts/dev_env.sh
	@# commerce-mcp bind-mounts data/build (fake ERP seed); create it so Docker does not.
	@mkdir -p data/build

up: env ## Core services + Odoo (profile erp); wait until healthy
	$(COMPOSE) --profile erp up -d --build --wait --wait-timeout 1200

up-rag: env ## Core + Odoo + TEI embed/rerank (profile rag; default from M4)
	$(COMPOSE) --profile erp --profile rag up -d --build --wait --wait-timeout 1200

up-obs: env ## Core + Odoo + Langfuse (profile obs)
	$(COMPOSE) -f infra/compose.obs.yml --profile erp --profile obs up -d --build --wait --wait-timeout 1200

up-lite: env ## Core services only, no Odoo (use ERP_ADAPTER=fake)
	$(COMPOSE) up -d --build --wait --wait-timeout 1200

down: ## Stop all services (volumes kept)
	$(COMPOSE) --profile erp --profile obs --profile rag down

logs: ## Follow logs (SERVICE=name to filter)
	$(COMPOSE) --profile erp --profile obs --profile rag logs -f --tail=100 $(SERVICE)

ps: ## Service status
	$(COMPOSE) --profile erp --profile obs --profile rag ps

data: ## Download pinned datasets (sha256-checked) and build data/build/*.jsonl (data.md §2)
	$(UV) run --frozen python data/download.py
	$(UV) run --frozen python data/transform_online_retail.py

odoo-bootstrap: ## Install Odoo modules, integration user + API key (→ .secrets/; also rotates it)
	$(UV) run --frozen python scripts/odoo_bootstrap.py

odoo-snapshot: ## fields_get over JSON-2 → specs/001-support-agent/contracts/odoo-fields.snapshot.json
	$(UV) run --frozen python scripts/odoo_introspect.py

test-odoo-addon: ## Odoo unit tests of harborline_trade in a throwaway database (needs make up)
	./scripts/odoo_test_addon.sh

SEED_NOW ?= 2026-12-09T00:00:00Z

seed: data ## Build data → PDFs → seed Odoo + logistics → data/seed_manifest.json → snapshot (needs make up)
	$(UV) run --frozen python data/documents.py data/build data/build/docs
	$(UV) run --frozen python data/seed_odoo.py --build data/build --docs data/build/docs \
		--logistics --require-empty --advance-to $(SEED_NOW) --manifest data/seed_manifest.json
	$(UV) run --frozen python data/snapshot_guard.py mark
	$(MAKE) dump

dump: ## Snapshot the Odoo DB + filestore (refuses unless the DB is in the fresh-seed state)
	./scripts/odoo_dump.sh

seed-fixtures: ## Seed the hand-made feature fixtures (tests/fixtures/erp) on top of the seeded Odoo
	$(UV) run --frozen python data/snapshot_guard.py clear
	$(UV) run --frozen python data/seed_odoo.py --build tests/fixtures/erp --label fixtures

odoo-fresh: ## Drop and recreate the Odoo database empty, then bootstrap (before a reproducible make seed)
	./scripts/odoo_fresh.sh

reset-odoo: ## Restore Odoo from data/snapshots (made by make seed) and re-issue the API key
	./scripts/odoo_reset.sh

test-odoo: reset-odoo seed-fixtures ## Contract suite + @odoo scenarios against the real Odoo (resets first)
	$(UV) run --frozen python data/snapshot_guard.py clear
	$(TEST_DB) pytest --workers 1 -- -m odoo -q

eval: ## Offline eval: replay classifier, bitext-dev, bitext-test from committed cassettes → evals/reports/<date>.md and <date>-bitext-split.md (dev v2 | dev v3 | test v3); then kb-dev and kb-test from evals/kb/cache → <date>-kb.md; then the SOP suites (need make up + make migrate): sop-dev with each gather model and sop-test → <date>-sop-dev-fast.md, <date>-sop-dev-reasoning.md, <date>-sop-test.md; then the M6.4 suites (reply and KB end-to-end need make up + make migrate): reply-dev, reply-test, guard-dev, guard-test, kb-e2e-dev, kb-e2e-test, and those of M8: request-dev, request-test, guard-m8-test, reply-m8-test → <date>-<suite>-replay.md, rendered from each replay's results
	$(UV) run --frozen python -m evals.run --report evals/reports/$$(date -u +%F).md --split-report evals/reports/$$(date -u +%F)-bitext-split.md
	$(UV) run --frozen python -m evals.kb.report --report evals/reports/$$(date -u +%F)-kb.md
	$(UV) run --frozen python -m evals.run --suite sop-dev --gather-model fast --report evals/reports/$$(date -u +%F)-sop-dev-fast.md
	$(UV) run --frozen python -m evals.run --suite sop-dev --gather-model reasoning --report evals/reports/$$(date -u +%F)-sop-dev-reasoning.md
	$(UV) run --frozen python -m evals.run --suite sop-test --report evals/reports/$$(date -u +%F)-sop-test.md
	$(UV) run --frozen python -m evals.run --suite reply-dev --report evals/reports/$$(date -u +%F)-reply-dev-replay.md
	$(UV) run --frozen python -m evals.run --suite reply-test --report evals/reports/$$(date -u +%F)-reply-test-replay.md
	$(UV) run --frozen python -m evals.run --suite guard-dev --report evals/reports/$$(date -u +%F)-guard-dev-replay.md
	$(UV) run --frozen python -m evals.run --suite guard-test --report evals/reports/$$(date -u +%F)-guard-test-replay.md
	$(UV) run --frozen python -m evals.run --suite kb-e2e-dev --report evals/reports/$$(date -u +%F)-kb-e2e-dev-replay.md
	$(UV) run --frozen python -m evals.run --suite kb-e2e-test --report evals/reports/$$(date -u +%F)-kb-e2e-test-replay.md
	$(UV) run --frozen python -m evals.run --suite request-dev --report evals/reports/$$(date -u +%F)-request-dev-replay.md
	$(UV) run --frozen python -m evals.run --suite request-test --report evals/reports/$$(date -u +%F)-request-test-replay.md
	$(UV) run --frozen python -m evals.run --suite guard-m8-test --report evals/reports/$$(date -u +%F)-guard-m8-test-replay.md
	$(UV) run --frozen python -m evals.run --suite reply-m8-test --report evals/reports/$$(date -u +%F)-reply-m8-test-replay.md

# The demo set (m6-plan change G): the four emails of evals/demo, end to end in the containers
# with MODEL_MODE=replay (committed cassettes; no model key reaches a container) at the
# registry's default autonomy. M6.4 (owner ruling 2026-12-21): the demo runs on its own database,
# harborline_demo, never the dev one, so it does not depend on how often it ran before. In order:
# start the shared services and TEI (profile rag); run the one-shot pg-bootstrap on its own
# (`up --wait` counts a one-shot's exit 0 as a failure; as in ci.yml); stop api, worker,
# commerce-mcp and logistics-mock; build the template harborline_demo_template when it is
# missing or stale (scripts/demo_db.py: migrations, checkpoint tables, KB ingest, the demo accounts, the
# logistics rows of the demo buyers); recreate harborline_demo from it; start the stack on it
# (HARBORLINE_DB_NAME, Valkey DB 2 via HARBORLINE_VALKEY_DB; fake ERP, fixed clock 2026-12-08);
# recreate commerce-mcp (a fresh fake ERP); issue the demo supervisor a one-day token that is
# captured into the driver's environment and never shown; run the host-side driver on the demo
# database. Only demo_db.py removes a database, and only the demo one or its template; no row
# of any other database is touched. `make up` afterwards is the dev stack again.
# `demo` does not need the console and does not start it (--scale console=0). `demo-ui` runs the same
# lines with DEMO_UI set: the console starts, and the scripted run in the last line is left out.
DEMO_SUPERVISOR ?= demo-supervisor@harborline.example
DEMO_UI :=
demo: env ## Demo set on its own database harborline_demo (recreated from a template each run): post the four demo emails to the containers (MODEL_MODE=replay, fake ERP, fixed clock 2026-12-08, TEI profile rag) and print each outcome
	@echo "make demo: the demo runs on its own database harborline_demo, recreated from its template on every run (the dev database is not touched); make up afterwards is the dev stack again"
	$(COMPOSE) --profile rag up -d --wait --wait-timeout 1800 postgres valkey minio mailpit tei-embed tei-rerank
	$(COMPOSE) run --rm pg-bootstrap
	$(COMPOSE) --profile erp --profile rag stop api worker commerce-mcp logistics-mock
	$(UV) run --frozen python scripts/demo_db.py template
	$(UV) run --frozen python scripts/demo_db.py reset
	HARBORLINE_DB_NAME=harborline_demo HARBORLINE_VALKEY_DB=2 HARBORLINE_FIXED_NOW=2026-12-08T10:00:00Z MODEL_MODE=replay ERP_ADAPTER=fake $(COMPOSE) --profile erp --profile rag up -d --build --wait --wait-timeout 1800 $(if $(DEMO_UI),,--scale console=0)
	HARBORLINE_DB_NAME=harborline_demo HARBORLINE_VALKEY_DB=2 HARBORLINE_FIXED_NOW=2026-12-08T10:00:00Z MODEL_MODE=replay ERP_ADAPTER=fake $(COMPOSE) --profile erp --profile rag up -d --no-deps --force-recreate --wait commerce-mcp
	@$(if $(DEMO_UI),exit 0; )set -o pipefail; demo_cred=$$($(UV) run --frozen python scripts/demo_db.py run -- python scripts/users.py issue-token --email $(DEMO_SUPERVISOR) --label demo --days 1 | tail -n 1) && \
	HARBORLINE_DEMO_PAT="$$demo_cred" MODEL_MODE=replay $(UV) run --frozen python scripts/demo_db.py run -- python -m evals.demo.driver

# The port is asked from the running container, so a changed CONSOLE_PORT is followed. The driver
# writes the access tokens to a file that only you can read and prints its path, never a token.
demo-ui: DEMO_UI := 1
demo-ui: demo ## The demo with a person: the same emails on the same database, but you approve and release in the console (docs/demo.md); Ctrl+C stops the waiting, the stack stays up
	@address=$$($(COMPOSE) port console 3000) && \
	MODEL_MODE=replay $(UV) run --frozen python scripts/demo_db.py run -- python -m evals.demo.driver --console "http://localhost:$${address##*:}" --console-file .secrets/demo_console.txt

# Record the demo again: the demo stack on a fresh database without its worker, then the recorder on
# this machine in the worker's place. It waits for the old worker's sign of life to expire (60 s).
demo-record: env ## Record the demo set again with real models (costs money, on the ledger; run make demo first)
	$(COMPOSE) --profile erp --profile rag stop api worker commerce-mcp logistics-mock console
	$(UV) run --frozen python scripts/demo_db.py reset
	HARBORLINE_DB_NAME=harborline_demo HARBORLINE_VALKEY_DB=2 HARBORLINE_FIXED_NOW=2026-12-08T10:00:00Z MODEL_MODE=replay ERP_ADAPTER=fake $(COMPOSE) --profile erp --profile rag up -d --no-deps --force-recreate --wait logistics-mock commerce-mcp api
	@sleep 65
	$(UV) run --frozen python scripts/demo_db.py run -- $(MAKE) test-live SUITE=demo

# The public demo (M9.1): the production compose file on this machine, on 127.0.0.1. It has its own
# containers, volumes and secrets (data/public, not in git) and stays apart from the dev stack, which
# is used only to make the bundle: Postgres for the demo database, the search model for a stale
# template. No model key: it refuses to start with one set.
PUBLIC_DIR := $(CURDIR)/data/public
PUBLIC_COMPOSE = PUBLIC_DIR=$(PUBLIC_DIR) docker compose --env-file $(PUBLIC_DIR)/secrets/settings.env -f infra/compose.prod.yml
demo-public-bundle: env
	$(COMPOSE) --profile rag up -d --wait --wait-timeout 1800 postgres tei-embed
	$(COMPOSE) run --rm pg-bootstrap
	$(COMPOSE) --profile erp stop api worker commerce-mcp logistics-mock
	$(UV) run --frozen python scripts/demo_db.py template
	$(UV) run --frozen python -m scripts.public_demo bundle $(PUBLIC_DIR)

demo-public: ## The public demo as it will run on the server: http://localhost:8088, recorded answers, one-click sign-in, reset every hour
	@$(UV) run --frozen python -m scripts.public_demo key-check
	$(MAKE) demo-public-bundle
	@./infra/public/make-secrets.sh $(PUBLIC_DIR)
	$(COMPOSE) build api worker commerce-mcp logistics-mock console
	$(PUBLIC_COMPOSE) up -d --force-recreate --wait --wait-timeout 600
	@echo "The public demo runs: open http://localhost:8088 (localhost, not 127.0.0.1). To end it: make demo-public-down"

demo-public-reset: ## Start the running public demo again now instead of at the next hour
	$(PUBLIC_COMPOSE) restart reset

demo-public-down: ## End the public demo (its volumes stay)
	$(PUBLIC_COMPOSE) down

# The live demo (M8.1, owner 2026-12-24): the demo stack with real models, on this machine only.
# infra/compose.live.yml gives the key to the worker and to nothing else; this target alone uses
# it. USD 0.50 per UTC day, checked before each call; data/live/ledger.jsonl keeps the count. The
# demo clock starts at 2026-12-08 10:00 UTC and runs. No mail is posted: the person writes them.
demo-live: env ## The demo with REAL models (costs money, at most USD 0.50 a day): write mails as a buyer in the console (docs/demo.md); make up, make demo or make down ends it. OBS=1: with traces in Langfuse
	$(COMPOSE) --profile rag up -d --wait --wait-timeout 1800 postgres valkey minio mailpit tei-embed tei-rerank
	$(COMPOSE) run --rm pg-bootstrap
	$(COMPOSE) --profile erp --profile rag stop api worker commerce-mcp logistics-mock
	$(UV) run --frozen python scripts/demo_db.py template
	$(UV) run --frozen python scripts/demo_db.py reset
	@mkdir -p data/live
	HARBORLINE_CLOCK_OFFSET_SECONDS=$$(( $$(date -u -d 2026-12-08T10:00:00Z +%s) - $$(date +%s) )) HARBORLINE_DB_NAME=harborline_demo HARBORLINE_VALKEY_DB=2 ERP_ADAPTER=fake $(COMPOSE) -f infra/compose.live.yml $(if $(filter 1,$(OBS)),-f infra/compose.obs.yml --profile obs) --profile rag up -d --build --force-recreate --wait --wait-timeout 1800 logistics-mock commerce-mcp api worker console $(if $(filter 1,$(OBS)),clickhouse langfuse-worker langfuse-web)
	@address=$$($(COMPOSE) port console 3000) && \
	MODEL_MODE=replay $(UV) run --frozen python scripts/demo_db.py run -- python -m evals.demo.live --console "http://localhost:$${address##*:}" --console-file .secrets/demo_console.txt

kb-ingest: ## Chunk, embed (TEI, needs make up-rag) and store kb/*.md in app.kb_documents / kb_chunks; unchanged versions are skipped
	$(UV) run --frozen python -m rag.ingest --kb-dir kb

# The KB eval cache (evals/kb/cache): real embeddings and rerank scores from TEI (needs make
# up-rag and make migrate; no chat model, no cost). Resumable. The rerank scores come from
# TEI_RERANK_URL, the CPU ONNX service (the runtime backend, plan §2.1; about 0.1 s per pair on
# an idle machine). PHASE=embed|dev|test|all (all = embed, dev, and test once params.json exists).
PHASE ?= all
kb-cache: ## Fill evals/kb/cache from TEI (PHASE=embed|dev|test|all; resumable); commit the cache afterwards
	$(UV) run --frozen python -m evals.kb.build_cache --phase $(PHASE)

kb-tune: ## Choose the retrieval parameters on the dev split from the cache → evals/kb/params.json: fusion by the ungated ranking, threshold = geometric mean of the lower edge (lowest threshold at which dev out-of-domain abstention is ≥ 0.90) and the upper edge (highest threshold with dev recall@6 ≥ 0.90 and MRR@6 ≥ 0.70: the gate levels, no extra margin); lower ≥ upper or lower = 0: non-zero exit, nothing written; refused once the held-out split has been run
	$(UV) run --frozen python -m evals.kb.tune

# Drift alarm on the gap between the CPU reranker (ONNX export, plan §2.1: the runtime backend
# and the source of the eval cache) and the official weights: 100 dev question/section pairs to
# both services. A report, not a precondition (owner ruling 2026-12-18). The reference must be
# running (the GPU service on port 18083 by default); no chat model, no cost, the held-out
# split is not used.
REFERENCE_URL ?= http://127.0.0.1:18083
kb-rerank-compare: ## Drift alarm: the gap of the CPU (ONNX) reranker to the official weights on 100 dev pairs (REFERENCE_URL=...): revisions, s per pair, largest score difference; non-zero exit above 0.005
	$(UV) run --frozen python -m evals.kb.rerank_compare --reference-url $(REFERENCE_URL)

# The console (apps/console) needs no Node on the machine: every command runs in the Node image
# pinned in apps/console/Dockerfile, as the calling user. Only apps/console is mounted: no .env,
# no .secrets, no docker socket, no compose network. Only the install and the audit get a network.
# The npm cache is apps/console/.npm-cache (git-ignored). Not yet part of `make check` (M7).
CONSOLE_NODE_IMAGE = $(shell sed -n 's/^ARG NODE_IMAGE=//p' apps/console/Dockerfile)
CONSOLE_RUN = docker run --rm --init --user "$$(id -u):$$(id -g)" --cap-drop ALL \
	--security-opt no-new-privileges -e HOME=/tmp -e NPM_CONFIG_CACHE=/app/.npm-cache \
	-e NEXT_TELEMETRY_DISABLED=1 -v "$(CURDIR)/apps/console:/app" -w /app
CONSOLE_OFFLINE = $(CONSOLE_RUN) --network none $(CONSOLE_NODE_IMAGE)

console-install: ## Console: npm ci from the lockfile, in the pinned Node container (install scripts off)
	$(CONSOLE_RUN) $(CONSOLE_NODE_IMAGE) npm ci

console-check: console-install ## Console: install, lint + format check, types, component tests, build; all in containers
	$(CONSOLE_OFFLINE) npm run lint
	$(CONSOLE_OFFLINE) npm run format:check
	$(CONSOLE_OFFLINE) npm run typecheck
	$(CONSOLE_OFFLINE) npm run test
	$(CONSOLE_OFFLINE) npm run build

console-contract: ## Write contracts/openapi-console.json from the API's models (a test fails when they differ)
	$(UV) run --frozen python -m scripts.console_contract

CONSOLE_CONTRACT = specs/001-support-agent/contracts/openapi-console.json
CONSOLE_TYPES = apps/console/src/api/generated

console-lock: ## Console: write package-lock.json for the present package.json (installs nothing)
	$(CONSOLE_RUN) $(CONSOLE_NODE_IMAGE) npm install --package-lock-only

# Offline, with one more mount: the contract, read-only, where openapi-ts.config.ts looks for it
# from /app.
console-types: console-install ## Console: generate the API types from contracts/openapi-console.json
	$(CONSOLE_RUN) --network none -v "$(CURDIR)/$(CONSOLE_CONTRACT):/$(CONSOLE_CONTRACT):ro" \
		$(CONSOLE_NODE_IMAGE) npm run generate:types

# Without committed types there is nothing to compare; once a screen imports them, the type check
# of console-check fails when they are missing.
console-types-check: ## Console: fail when the committed API types are not those of the contract
	@tracked="$$(git ls-files -- $(CONSOLE_TYPES))" || exit 1; \
	if [ -z "$$tracked" ]; then \
		echo "console-types-check: no types are committed yet, nothing compared"; \
	else \
		$(MAKE) --no-print-directory console-types || exit 1; \
		changed="$$(git status --porcelain -- $(CONSOLE_TYPES))" || exit 1; \
		if [ -n "$$changed" ]; then \
			echo "$$changed"; \
			echo "the committed types differ: run make console-types and commit $(CONSOLE_TYPES)"; \
			exit 1; \
		fi; \
	fi

# The browser tests (apps/console/e2e, M7.B8): local only, never in CI, no model call. Their package
# and lockfile are their own, so the console image and console-check stay as they are. The browser
# runs in the Playwright image pinned in scripts/console_e2e.sh and writes the pictures of
# docs/demo.md to docs/img. One run uses the demo up: every run needs a new demo-ui.
console-e2e-install: ## Browser tests: npm ci from their lockfile and the type check, in the pinned Node container
	$(CONSOLE_RUN) -w /app/e2e $(CONSOLE_NODE_IMAGE) npm ci
	$(CONSOLE_RUN) -w /app/e2e --network none $(CONSOLE_NODE_IMAGE) npm run typecheck

console-e2e: console-e2e-install ## Browser tests against a demo-ui that waits in another terminal (just started, nothing decided yet)
	@COMPOSE='$(COMPOSE)' UV='$(UV)' ./scripts/console_e2e.sh run

console-e2e-all: console-e2e-install ## Start demo-ui, run the browser tests, wait for the four results of the demo: one exit code
	@COMPOSE='$(COMPOSE)' UV='$(UV)' ./scripts/console_e2e.sh all

console-audit: ## Console: npm audit of the runtime packages; fails on a high or critical advisory
	$(CONSOLE_RUN) $(CONSOLE_NODE_IMAGE) npm audit --omit=dev --audit-level=high

# The ONLY target that calls a real model (on demand; never CI, never nightly). Not listed in
# .PHONY on purpose: the live-guard test reads any line naming it as a dependency. Needs
# ANTHROPIC_API_KEY in .env; every call goes through the cost ledger (evals/ledger/).
# sop-dev is recorded once per sop_gather model: GATHER_MODEL=fast and GATHER_MODEL=reasoning
# (owner ruling 3); sop-test takes no GATHER_MODEL (the registry's value). The SOP suites need
# make up and make migrate. A run stopped by the ledger (exit 4) is resumed by the same command.
test-live: ## Record missing cassettes of one suite against the real model: make test-live SUITE=<classifier|bitext-dev|bitext-test|sop-dev|sop-test|reply-dev|reply-test|guard-dev|guard-test|kb-e2e-dev|kb-e2e-test|request-dev|request-test|guard-m8-test|reply-m8-test|golden-dev|golden-test|demo> [GATHER_MODEL=<fast|reasoning>, sop-dev only] [ALLOW_RERECORD=1 RERECORD_REASON='...': record a split with a committed result, logged in the ledger]
	@test -n "$(SUITE)" || { echo "make test-live needs a suite: make test-live SUITE=<suite>" >&2; exit 2; }
	$(UV) run --frozen python -m evals.run --suite '$(SUITE)' $(if $(GATHER_MODEL),--gather-model '$(GATHER_MODEL)') --record $(if $(ALLOW_RERECORD),--allow-rerecord --rerecord-reason '$(RERECORD_REASON)') --report 'evals/reports/'$$(date -u +%F)'-$(SUITE)$(if $(GATHER_MODEL),-$(GATHER_MODEL)).md'
