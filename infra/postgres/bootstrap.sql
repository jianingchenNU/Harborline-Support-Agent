-- Idempotent roles/databases/schemas added after M0 (runs on every `make up`, on fresh AND
-- existing volumes; the init/ scripts only run on an empty volume). Passwords come from the
-- environment via \getenv, never from the command line. ALTER ROLE keeps them in sync with .env.
\set ON_ERROR_STOP on
\getenv odoo_pw ODOO_DB_PASSWORD
\getenv logistics_pw LOGISTICS_DB_PASSWORD
\getenv mcp_pw MCP_DB_PASSWORD
\getenv mcp_app_pw MCP_APP_DB_PASSWORD

-- Odoo 19 (system of record): own role + database on the shared server (Constitution X).
-- CREATEDB lets `make test-odoo-addon` create throwaway test databases (dev only).
SELECT 'CREATE ROLE odoo' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'odoo') \gexec
SELECT format('ALTER ROLE odoo WITH LOGIN CREATEDB PASSWORD %L', :'odoo_pw') \gexec
SELECT 'CREATE DATABASE odoo OWNER odoo ENCODING ''UTF8'' TEMPLATE template0'
  WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'odoo') \gexec

-- commerce-mcp: own role (schema `mcp` below): idempotency keys, approval-token uses, the
-- append-only write audit. Never the app's role (plan §9/§10 least privilege).
SELECT 'CREATE ROLE mcp' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp') \gexec
SELECT format('ALTER ROLE mcp WITH LOGIN PASSWORD %L', :'mcp_pw') \gexec
GRANT CONNECT ON DATABASE harborline TO mcp;
-- Runtime role of commerce-mcp: owns nothing; its table grants come from the mcp migration
-- m0003 (SELECT/INSERT/UPDATE idempotency_keys, SELECT/INSERT on the rest). `mcp` (the owner)
-- only runs migrations (M2 gate G12).
SELECT 'CREATE ROLE mcp_app' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp_app') \gexec
SELECT format('ALTER ROLE mcp_app WITH LOGIN PASSWORD %L', :'mcp_app_pw') \gexec
GRANT CONNECT ON DATABASE harborline TO mcp_app;

-- logistics-mock: own role + schema in the harborline database (plan §9 least privilege).
SELECT 'CREATE ROLE logistics' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics') \gexec
SELECT format('ALTER ROLE logistics WITH LOGIN PASSWORD %L', :'logistics_pw') \gexec
GRANT CONNECT ON DATABASE harborline TO logistics;
\connect harborline
CREATE SCHEMA IF NOT EXISTS logistics AUTHORIZATION logistics;
ALTER ROLE logistics IN DATABASE harborline SET search_path = logistics;
CREATE SCHEMA IF NOT EXISTS mcp AUTHORIZATION mcp;
ALTER ROLE mcp IN DATABASE harborline SET search_path = mcp;
ALTER ROLE mcp_app IN DATABASE harborline SET search_path = mcp;
-- No CREATE anywhere for the runtime role (public schema included on PG >= 15 by default).
REVOKE CREATE ON SCHEMA public FROM mcp_app;
