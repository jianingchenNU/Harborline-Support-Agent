#!/usr/bin/env bash
# Run harborline_trade's Odoo tests in a throwaway database inside the running odoo container.
# Fails on a non-zero exit or any test failure/error line in the log.
set -euo pipefail
cd "$(dirname "$0")/.."
COMPOSE=(docker compose --env-file .env -f infra/compose.dev.yml)
DB=hl_addon_test
LOG=${ODOO_TEST_LOG:-$(mktemp)}
drop() { "${COMPOSE[@]}" exec -T postgres dropdb -U postgres --if-exists --force "$DB" >/dev/null; }
drop
set +e
"${COMPOSE[@]}" exec -T odoo odoo -c /tmp/odoo.conf -d "$DB" --http-port=8099 \
  -i harborline_trade --test-tags /harborline_trade --stop-after-init --log-level=test >"$LOG" 2>&1
rc=$?
set -e
drop
grep -E "(ERROR|FAIL|Ran [0-9]+ tests|tests? (passed|failed)|odoo.tests.stats|harborline_trade.*: )" "$LOG" \
  | grep -vE "^\s*$" | tail -40 || true
if [[ $rc -ne 0 ]] || grep -qE " (ERROR|CRITICAL) |^FAIL:|FAIL: " "$LOG"; then
  echo "test-odoo-addon: FAILED (exit $rc)" >&2
  echo "full log: $LOG" >&2
  exit 1
fi
rm -f "$LOG"
echo "test-odoo-addon: OK"
