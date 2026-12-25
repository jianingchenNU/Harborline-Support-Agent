#!/usr/bin/env bash
# db-init of infra/compose.prod.yml: the roles (passwords from the environment, never on a command
# line), then the template database from /bundle/demo.dump, unless it is already this bundle's.
set -euo pipefail
template=harborline_demo_template
psql=(psql -X -q -v ON_ERROR_STOP=1)

"${psql[@]}" -d postgres <<'SQL'
\getenv app_pw APP_DB_PASSWORD
\getenv api_pw APP_API_DB_PASSWORD
\getenv worker_pw APP_WORKER_DB_PASSWORD
\getenv mcp_pw MCP_DB_PASSWORD
\getenv mcp_app_pw MCP_APP_DB_PASSWORD
\getenv logistics_pw LOGISTICS_DB_PASSWORD
SELECT format('CREATE ROLE %I', r) FROM unnest(ARRAY['app','app_api','app_worker','mcp','mcp_app','logistics']) r
  WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) \gexec
SELECT format('ALTER ROLE app LOGIN PASSWORD %L', :'app_pw') \gexec
SELECT format('ALTER ROLE app_api LOGIN PASSWORD %L', :'api_pw') \gexec
SELECT format('ALTER ROLE app_worker LOGIN PASSWORD %L', :'worker_pw') \gexec
SELECT format('ALTER ROLE mcp LOGIN PASSWORD %L', :'mcp_pw') \gexec
SELECT format('ALTER ROLE mcp_app LOGIN PASSWORD %L', :'mcp_app_pw') \gexec
SELECT format('ALTER ROLE logistics LOGIN PASSWORD %L', :'logistics_pw') \gexec
ALTER ROLE app SET search_path = app, public;
SQL

wanted=$(cat /bundle/VERSION)
[[ $wanted =~ ^[0-9a-f]{64}$ ]] || { echo "init-db: the bundle has no version" >&2; exit 1; }
found=$("${psql[@]}" -d postgres -At -c \
  "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = '$template'")
if [[ $found == "$wanted" ]]; then
  echo "init-db: the template is up to date"
  exit 0
fi
"${psql[@]}" -d postgres -c "DROP DATABASE IF EXISTS $template WITH (FORCE)"
"${psql[@]}" -d postgres -c "CREATE DATABASE $template OWNER app ENCODING 'UTF8' TEMPLATE template0"
pg_restore --exit-on-error -d "$template" /bundle/demo.dump
"${psql[@]}" -d postgres -c "COMMENT ON DATABASE $template IS '$wanted'"  # last: a broken copy has none
echo "init-db: the template is restored"
