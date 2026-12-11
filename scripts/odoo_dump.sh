#!/usr/bin/env bash
# Snapshot the seeded Odoo database + filestore for `make reset-odoo` (git-ignored).
set -euo pipefail
cd "$(dirname "$0")/.."
COMPOSE=(docker compose --env-file .env -f infra/compose.dev.yml --profile erp)
DB=${ODOO_DB:-odoo}
mkdir -p data/snapshots
"${COMPOSE[@]}" exec -T postgres pg_dump -U postgres -Fc "$DB" >data/snapshots/odoo_seed.dump
"${COMPOSE[@]}" exec -T odoo tar czf - -C /var/lib/odoo/filestore "$DB" >data/snapshots/odoo_filestore.tgz
ls -la data/snapshots | sed 1d
