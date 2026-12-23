-- Idempotent roles/databases/schemas added after M0 (runs on every `make up`, on fresh AND
-- existing volumes; the init/ scripts only run on an empty volume). Passwords come from the
-- environment via \getenv, never from the command line. ALTER ROLE keeps them in sync with .env.
\set ON_ERROR_STOP on
\getenv odoo_pw ODOO_DB_PASSWORD
\getenv logistics_pw LOGISTICS_DB_PASSWORD
\getenv mcp_pw MCP_DB_PASSWORD
\getenv mcp_app_pw MCP_APP_DB_PASSWORD
\getenv app_worker_pw APP_WORKER_DB_PASSWORD
\getenv app_api_pw APP_API_DB_PASSWORD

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

-- Worker role (M5.1a): owns the LangGraph checkpoint schema (created below, after \connect)
-- and nothing in `app`; its runtime privileges on `app` come from app migration 0005. Owner
-- ruling C (2026-12-18): checkpoints hold email text and tool results, so their schema is
-- readable and writable by the worker role only; mcp_app (and app) have no access.
SELECT 'CREATE ROLE app_worker' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_worker') \gexec
SELECT format('ALTER ROLE app_worker WITH LOGIN PASSWORD %L', :'app_worker_pw') \gexec
GRANT CONNECT ON DATABASE harborline TO app_worker;

-- API role (M5.4a, m5b-plan §2.8): what compose `api` runs as. Owns nothing; its privileges on
-- `app` come from app migration 0006 (the schema owner `app` only runs migrations, the users
-- CLI and test setup). It never reads the approval-token column or the checkpoint schema.
SELECT 'CREATE ROLE app_api' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_api') \gexec
SELECT format('ALTER ROLE app_api WITH LOGIN PASSWORD %L', :'app_api_pw') \gexec
GRANT CONNECT ON DATABASE harborline TO app_api;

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
-- LangGraph checkpoints: only app_worker (the owner) may use the schema; no grant to anyone
-- else. The checkpointer sets its own search_path (options=-csearch_path=lg_checkpoints).
CREATE SCHEMA IF NOT EXISTS lg_checkpoints AUTHORIZATION app_worker;
REVOKE ALL ON SCHEMA lg_checkpoints FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM app_worker;
REVOKE CREATE ON SCHEMA public FROM app_api;

-- Migration round trips (owner ruling 2026-12-21): a downgrade deletes real rows, so alembic
-- downgrade runs only on this database (tests/fakes/migration_db.py), never on `harborline`.
-- Created once, owned by `app` (the role the migrations run as); never dropped here. `app` gets
-- no CREATEDB: the superuser of this script creates it. `app`'s search_path is role-wide (init).
SELECT 'CREATE DATABASE harborline_migrations_test OWNER app ENCODING ''UTF8'' TEMPLATE template0'
  WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'harborline_migrations_test') \gexec
\connect harborline_migrations_test
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION app;
CREATE SCHEMA IF NOT EXISTS lg_checkpoints AUTHORIZATION app_worker;
REVOKE ALL ON SCHEMA lg_checkpoints FROM PUBLIC;
