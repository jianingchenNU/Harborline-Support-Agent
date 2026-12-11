# Harborline Support Agent — developer entry points (see AGENTS.md "Commands").
SHELL := /bin/bash
.DEFAULT_GOAL := help
UV ?= uv
PYTEST_MARKERS ?= not live and not (odoo and not deterministic)

COMPOSE := docker compose --env-file .env -f infra/compose.dev.yml
# Second Alembic env: logistics-mock (schema `logistics`, role `logistics`).
LOGISTICS_ALEMBIC := $(UV) run --frozen alembic -c services/logistics-mock/alembic.ini

.PHONY: help sync lint fmt typecheck test check migrate alembic-check env up up-rag up-obs up-lite down logs ps data odoo-bootstrap odoo-snapshot test-odoo-addon test-odoo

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

typecheck: ## pyright (strict on packages/*)
	$(UV) run --frozen pyright

test: ## Deterministic tests (no live models, no Odoo)
	$(UV) run --frozen pytest -m "$(PYTEST_MARKERS)"

migrate: ## Apply Alembic migrations (schema app, then schema logistics)
	$(UV) run --frozen alembic upgrade head
	$(LOGISTICS_ALEMBIC) upgrade head

alembic-check: migrate ## Fail if models and migrations differ (both Alembic envs)
	$(UV) run --frozen alembic check
	$(LOGISTICS_ALEMBIC) check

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

test-odoo: ## ErpGateway contract suite + @odoo scenarios against the real Odoo (needs make up + seed)
	$(UV) run --frozen pytest -m odoo -q
