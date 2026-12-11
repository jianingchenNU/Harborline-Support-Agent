# Harborline Support Agent — developer entry points (see AGENTS.md "Commands").
SHELL := /bin/bash
.DEFAULT_GOAL := help
UV ?= uv
PYTEST_MARKERS ?= not live and not (odoo and not deterministic)

COMPOSE := docker compose --env-file .env -f infra/compose.dev.yml

.PHONY: help sync lint fmt typecheck test check migrate alembic-check env up up-rag up-obs up-lite down logs ps data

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

migrate: ## Apply Alembic migrations (schema app)
	$(UV) run --frozen alembic upgrade head

alembic-check: migrate ## Fail if models and migrations differ
	$(UV) run --frozen alembic check

check: lint typecheck test alembic-check ## Lint + typecheck + deterministic tests + alembic check

.env:
	./scripts/dev_env.sh

env: .env ## Create .env with generated dev secrets (never overwrites)

up: .env ## Start core services and wait until healthy (no Odoo yet; see tasks M1)
	$(COMPOSE) up -d --wait --wait-timeout 1200

up-rag: .env ## Core services + TEI embed/rerank (profile rag; default from M4)
	$(COMPOSE) --profile rag up -d --wait --wait-timeout 1200

up-obs: .env ## Core services + Langfuse (profile obs)
	$(COMPOSE) --profile obs up -d --wait --wait-timeout 1200

up-lite: up ## Same as up until Odoo arrives in M1 (ERP_ADAPTER=fake)

down: ## Stop all services (volumes kept)
	$(COMPOSE) --profile obs --profile rag down

logs: ## Follow logs (SERVICE=name to filter)
	$(COMPOSE) --profile obs --profile rag logs -f --tail=100 $(SERVICE)

ps: ## Service status
	$(COMPOSE) --profile obs --profile rag ps

data: ## Download pinned datasets (sha256-checked) and build data/build/*.jsonl (data.md §2)
	$(UV) run --frozen python data/download.py
	$(UV) run --frozen python data/transform_online_retail.py
