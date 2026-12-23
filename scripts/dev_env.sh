#!/usr/bin/env bash
# Create .env from .env.example with generated dev secrets, or — if .env exists — append only
# the keys that are missing (new keys from later phases). Existing lines are never changed, with
# ONE exception: the one-time MCP_DATABASE_URL rewrite below (a pre-G12 .env whose
# MCP_DATABASE_URL names the schema owner `mcp` gets it re-derived for the runtime role
# `mcp_app`, the owner URL moving to MCP_MIGRATE_DATABASE_URL).
# Values: `__GENERATE__` → random 32-byte hex; `__DERIVED__` → computed from other keys below.
# EMAIL_WEBHOOK_SECRET is named in .env.example with an EMPTY value (no default anywhere, owner
# decision E): here it is generated when the key is missing or empty in .env; a non-empty value
# is never changed.
# MCP_SERVICE_TOKEN (M5.2a; commerce-mcp refuses to start without it) is treated the same way:
# an empty line left from the commented M2 example is replaced, a set value is kept.
# HOST_UID / HOST_GID (M5.2a follow-up): the invoking user's uid and gid (`id -u`, `id -g`), the
# user the dev compose file runs commerce-mcp as so it can read the 0600 Odoo key file; the
# script refuses to run as root (uid or gid 0) and then writes nothing.
# .secrets/odoo_api_key (SECRETS_DIR overrides .secrets, for testing only): created empty with
# mode 0600 when missing, so the compose bind mount (create_host_path false) finds a file; an
# existing file is never read, rewritten or re-moded.
# Secrets are never printed.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
ENV_FILE=${ENV_FILE:-.env}  # override only for testing the script
SECRETS_DIR=${SECRETS_DIR:-.secrets}  # override only for testing the script

# A second git worktree uses the main worktree's settings (make link-env): two sets of passwords
# for one Postgres server would lock each other out at the next pg-bootstrap.
if [[ -L $ENV_FILE ]]; then
  echo "dev_env.sh: $ENV_FILE is a link; run make env, make up and make demo in the main worktree" >&2
  exit 1
fi
if [[ $ENV_FILE == .env && -f .git && ! -e .env ]]; then
  echo "dev_env.sh: this is a second worktree; run make link-env instead" >&2
  exit 1
fi

# Bash's UID is readonly, hence HOST_UID / HOST_GID. Checked before anything is written.
host_uid=$(id -u)
host_gid=$(id -g)
if [[ $host_uid == 0 || $host_gid == 0 ]]; then
  echo "dev_env.sh: refusing to run as root (uid or gid 0); run make env as your own user" >&2
  exit 1
fi

[[ -f "$ENV_FILE" ]] || : > "$ENV_FILE"
tmp=$(mktemp)
trap 'rm -f "$tmp" "$tmp.new"' EXIT
cp "$ENV_FILE" "$tmp"

has() { grep -qE "^$1=" "$tmp"; }
get() { grep -E "^$1=" "$tmp" | head -1 | cut -d= -f2-; }

derive() {
  case "$1" in
    DATABASE_URL) echo "postgresql+asyncpg://app:$(get APP_DB_PASSWORD)@127.0.0.1:$(get PG_PORT)/harborline" ;;
    VALKEY_URL) echo "redis://:$(get VALKEY_PASSWORD)@127.0.0.1:$(get VALKEY_PORT)/1" ;;
    S3_ENDPOINT_URL) echo "http://127.0.0.1:$(get S3_PORT)" ;;
    ODOO_URL) echo "http://127.0.0.1:$(get ODOO_PORT)" ;;
    LOGISTICS_DATABASE_URL) echo "postgresql+asyncpg://logistics:$(get LOGISTICS_DB_PASSWORD)@127.0.0.1:$(get PG_PORT)/harborline" ;;
    MCP_MIGRATE_DATABASE_URL) echo "postgresql+asyncpg://mcp:$(get MCP_DB_PASSWORD)@127.0.0.1:$(get PG_PORT)/harborline" ;;
    MCP_DATABASE_URL) echo "postgresql+asyncpg://mcp_app:$(get MCP_APP_DB_PASSWORD)@127.0.0.1:$(get PG_PORT)/harborline" ;;
    # psycopg DSN (LangGraph checkpointer), hence the plain postgresql:// scheme.
    CHECKPOINT_DATABASE_URL) echo "postgresql://app_worker:$(get APP_WORKER_DB_PASSWORD)@127.0.0.1:$(get PG_PORT)/harborline" ;;
    API_DATABASE_URL) echo "postgresql+asyncpg://app_api:$(get APP_API_DB_PASSWORD)@127.0.0.1:$(get PG_PORT)/harborline" ;;
    HOST_UID) echo "$host_uid" ;;
    HOST_GID) echo "$host_gid" ;;
    *) echo "dev_env.sh: no derivation rule for $1" >&2; exit 1 ;;
  esac
}

added=0
# One-time upgrade (M2 gate G12, round 2 R10): before the role split MCP_DATABASE_URL was the
# schema owner `mcp`. If MCP_MIGRATE_DATABASE_URL is missing and MCP_DATABASE_URL still names
# role `mcp`, drop that line so both are derived below (owner → MCP_MIGRATE_DATABASE_URL,
# runtime → `mcp_app`). This is the only existing line the script ever replaces; the value is
# derived, never hand-written, and never printed. `grep -v` exits 1 when it prints nothing (the
# line was the only one), which is not an error here; the scratch copy "$tmp.new" is removed by
# the EXIT trap whatever happens.
if ! has MCP_MIGRATE_DATABASE_URL && grep -qE '^MCP_DATABASE_URL=postgresql\+asyncpg://mcp:' "$tmp"; then
  grep -vE '^MCP_DATABASE_URL=' "$tmp" > "$tmp.new" || true
  mv "$tmp.new" "$tmp"
  echo "dev_env.sh: MCP_DATABASE_URL now uses the runtime role mcp_app (owner → MCP_MIGRATE_DATABASE_URL)"
fi
# Keys that must hold a generated secret even when .env has them with an empty value: an empty
# line is replaced, a missing key is added, a set value is kept. Never printed.
for key in EMAIL_WEBHOOK_SECRET MCP_SERVICE_TOKEN; do
  if grep -qE "^$key=[[:space:]]*$" "$tmp"; then
    grep -vE "^$key=" "$tmp" > "$tmp.new" || true
    mv "$tmp.new" "$tmp"
  fi
  if ! has "$key"; then
    echo "$key=$(openssl rand -hex 32)" >> "$tmp"
    added=$((added + 1))
  fi
done
# Pass 1: literal and generated values (derived ones may depend on them).
while IFS= read -r line; do
  [[ $line =~ ^([A-Z0-9_]+)=(.*)$ ]] || continue
  key=${BASH_REMATCH[1]} value=${BASH_REMATCH[2]}
  has "$key" && continue
  [[ $value == __DERIVED__ ]] && continue
  [[ $value == __GENERATE__ ]] && value=$(openssl rand -hex 32)
  echo "$key=$value" >> "$tmp"
  added=$((added + 1))
done < .env.example
# Pass 2: derived values.
while IFS= read -r line; do
  [[ $line =~ ^([A-Z0-9_]+)=__DERIVED__$ ]] || continue
  key=${BASH_REMATCH[1]}
  has "$key" && continue
  echo "$key=$(derive "$key")" >> "$tmp"
  added=$((added + 1))
done < .env.example

cp "$tmp" "$ENV_FILE"
chmod 600 "$ENV_FILE"
echo "dev_env.sh: $ENV_FILE ready ($added key(s) added; existing values unchanged)"

# Odoo API key file: make sure a file exists for the read-only bind mount. Only existence is
# tested (also a dangling link counts, so nothing is written through it); noclobber makes the
# create fail rather than truncate if a file appears meanwhile. umask 077 → mode 0600.
mkdir -p "$SECRETS_DIR"
key_file="$SECRETS_DIR/odoo_api_key"
if [[ ! -e $key_file && ! -L $key_file ]]; then
  (set -o noclobber; : > "$key_file")
  echo "dev_env.sh: created an empty $key_file (mode 0600); make odoo-bootstrap writes the key"
fi

# Approval-token signing/verify keys (Ed25519) in .secrets/: created once, never overwritten,
# never printed (scripts/approval_keys.py).
if command -v uv >/dev/null 2>&1; then
  uv run --frozen python scripts/approval_keys.py ensure --dir "$SECRETS_DIR"
else
  echo "dev_env.sh: uv not found; run 'uv run --frozen python scripts/approval_keys.py ensure --dir .secrets'" >&2
fi
