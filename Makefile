# Harborline Support Agent — developer entry points (see AGENTS.md "Commands").
SHELL := /bin/bash
.DEFAULT_GOAL := help
UV ?= uv
PYTEST_MARKERS ?= not live and not (odoo and not deterministic)

.PHONY: help sync lint fmt typecheck test check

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

check: lint typecheck test ## Lint + typecheck + deterministic tests
