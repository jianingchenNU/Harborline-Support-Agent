#!/usr/bin/env bash
# Restore Odoo from data/snapshots (made by `make seed`) in well under a minute, then re-issue
# the integration API key (the dump holds the key valid at dump time; .secrets may be newer).
set -euo pipefail
cd "$(dirname "$0")/.."
COMPOSE=(docker compose --env-file .env -f infra/compose.dev.yml --profile erp)
DUMP=data/snapshots/odoo_seed.dump
FILES=data/snapshots/odoo_filestore.tgz
DB=${ODOO_DB:-odoo}
[[ -f $DUMP && -f $FILES ]] || { echo "no snapshot: run make seed first" >&2; exit 1; }
"${COMPOSE[@]}" stop odoo >/dev/null
"${COMPOSE[@]}" exec -T postgres dropdb -U postgres --if-exists --force "$DB"
"${COMPOSE[@]}" exec -T postgres createdb -U postgres -O odoo -E UTF8 -T template0 "$DB"
"${COMPOSE[@]}" exec -T postgres pg_restore -U postgres -d "$DB" --no-owner --role=odoo <"$DUMP"
"${COMPOSE[@]}" run --rm --no-deps -T --entrypoint sh odoo \
  -c "rm -rf /var/lib/odoo/filestore/$DB && mkdir -p /var/lib/odoo/filestore && tar xzf - -C /var/lib/odoo/filestore" <"$FILES"
"${COMPOSE[@]}" up -d --wait odoo >/dev/null
# The snapshot holds the addon version it was dumped with: upgrade harborline_trade to the code
# in this checkout (new models, fields, triggers), then restart so the server loads the schema.
"${COMPOSE[@]}" exec -T odoo odoo -c /tmp/odoo.conf -d "$DB" --no-http --stop-after-init \
  -u harborline_trade >/dev/null
"${COMPOSE[@]}" restart odoo >/dev/null
"${COMPOSE[@]}" up -d --wait odoo >/dev/null
uv run --frozen python scripts/odoo_bootstrap.py --key-only
echo "reset-odoo: restored $DB from $DUMP"
