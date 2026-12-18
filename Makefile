# Harborline Support Agent — developer entry points (see AGENTS.md "Commands").
SHELL := /bin/bash
.DEFAULT_GOAL := help
UV ?= uv
PYTEST_MARKERS ?= not live and not (odoo and not deterministic)

COMPOSE := docker compose --env-file .env -f infra/compose.dev.yml
# Second Alembic env: logistics-mock (schema `logistics`, role `logistics`).
LOGISTICS_ALEMBIC := $(UV) run --frozen alembic -c services/logistics-mock/alembic.ini
# Third Alembic env: commerce-mcp (schema `mcp`; runs as the owner role `mcp` from
# MCP_MIGRATE_DATABASE_URL; the runtime role `mcp_app` (MCP_DATABASE_URL) gets grants only).
MCP_ALEMBIC := $(UV) run --frozen alembic -c services/commerce-mcp/alembic.ini

.PHONY: dump odoo-fresh help sync lint fmt typecheck test check migrate alembic-check env up up-rag up-obs up-lite down logs ps data odoo-bootstrap odoo-snapshot test-odoo-addon test-odoo seed seed-fixtures reset-odoo hooks eval kb-ingest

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

test: ## Deterministic tests (no live models, no Odoo)
	$(UV) run --frozen pytest -m "$(PYTEST_MARKERS)"

migrate: ## Apply Alembic migrations (schemas app, logistics, mcp); run make up first (pg-bootstrap creates the roles, e.g. mcp_app)
	$(UV) run --frozen alembic upgrade head
	$(LOGISTICS_ALEMBIC) upgrade head
	$(MCP_ALEMBIC) upgrade head

alembic-check: migrate ## Fail if models and migrations differ (all three Alembic envs)
	$(UV) run --frozen alembic check
	$(LOGISTICS_ALEMBIC) check
	$(MCP_ALEMBIC) check

# migrate runs before test: the integration tests use the migrated schemas.
check: lint typecheck migrate test alembic-check ## Lint + typecheck + tests + alembic check

env: ## Create .env, or append keys new in .env.example (never changes existing lines)
	./scripts/dev_env.sh

up: env ## Core services + Odoo (profile erp); wait until healthy
	$(COMPOSE) --profile erp up -d --wait --wait-timeout 1200

up-rag: env ## Core + Odoo + TEI embed/rerank (profile rag; default from M4)
	$(COMPOSE) --profile erp --profile rag up -d --wait --wait-timeout 1200

up-obs: env ## Core + Odoo + Langfuse (profile obs)
	$(COMPOSE) --profile erp --profile obs up -d --wait --wait-timeout 1200

up-lite: env ## Core services only, no Odoo (use ERP_ADAPTER=fake)
	$(COMPOSE) up -d --wait --wait-timeout 1200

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
	$(UV) run --frozen pytest -m odoo -q

eval: ## Offline eval: replay classifier, bitext-dev, bitext-test from committed cassettes → evals/reports/<date>.md and <date>-bitext-split.md (dev v2 | dev v3 | test v3)
	$(UV) run --frozen python -m evals.run --report evals/reports/$$(date -u +%F).md --split-report evals/reports/$$(date -u +%F)-bitext-split.md

kb-ingest: ## Chunk, embed (TEI, needs make up-rag) and store kb/*.md in app.kb_documents / kb_chunks; unchanged versions are skipped
	$(UV) run --frozen python -m rag.ingest --kb-dir kb

# The ONLY target that calls a real model (on demand; never CI, never nightly). Not listed in
# .PHONY on purpose: the live-guard test reads any line naming it as a dependency. Needs
# ANTHROPIC_API_KEY in .env; every call goes through the cost ledger (evals/ledger/).
test-live: ## Record missing cassettes of one suite against the real model: make test-live SUITE=<classifier|bitext-dev|bitext-test>
	@test -n "$(SUITE)" || { echo "make test-live needs a suite: make test-live SUITE=<suite>" >&2; exit 2; }
	$(UV) run --frozen python -m evals.run --suite '$(SUITE)' --record --report 'evals/reports/'$$(date -u +%F)'-$(SUITE).md'
