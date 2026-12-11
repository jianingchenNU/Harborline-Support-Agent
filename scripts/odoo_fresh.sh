#!/usr/bin/env bash
# Recreate an empty Odoo database (the container entrypoint installs `base` on start), then run
# the normal bootstrap (modules, addon, integration user, API key). Used before `make seed` so
# that each seed run starts from the same empty state (reproducibility gate).
set -euo pipefail
cd "$(dirname "$0")/.."
COMPOSE=(docker compose --env-file .env -f infra/compose.dev.yml --profile erp)
DB=${ODOO_DB:-odoo}
"${COMPOSE[@]}" stop odoo >/dev/null
"${COMPOSE[@]}" exec -T postgres dropdb -U postgres --if-exists --force "$DB"
"${COMPOSE[@]}" exec -T postgres createdb -U postgres -O odoo -E UTF8 -T template0 "$DB"
"${COMPOSE[@]}" run --rm --no-deps -T --entrypoint sh odoo -c "rm -rf /var/lib/odoo/filestore/$DB"
"${COMPOSE[@]}" up -d --wait odoo >/dev/null
uv run --frozen python scripts/odoo_bootstrap.py
echo "odoo-fresh: $DB recreated and bootstrapped"
