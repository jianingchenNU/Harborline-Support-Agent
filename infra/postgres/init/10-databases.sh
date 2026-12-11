#!/usr/bin/env bash
# Runs once on first start of an empty data volume (docker-entrypoint-initdb.d).
# One server, separate databases and least-privilege roles (plan §9, Constitution X).
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v app_pw="$APP_DB_PASSWORD" -v lf_pw="$LANGFUSE_DB_PASSWORD" <<'SQL'
CREATE ROLE app LOGIN PASSWORD :'app_pw';
CREATE DATABASE harborline OWNER app;
CREATE ROLE langfuse LOGIN PASSWORD :'lf_pw';
CREATE DATABASE langfuse OWNER langfuse;
\connect harborline
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION app;
ALTER ROLE app SET search_path = app, public;
SQL
