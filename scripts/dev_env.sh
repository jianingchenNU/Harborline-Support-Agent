#!/usr/bin/env bash
# Create .env from .env.example with generated dev secrets. Never overwrites an existing .env.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -f .env ]] && { echo ".env exists; leaving it unchanged"; exit 0; }
umask 077
tmp=$(mktemp)
while IFS= read -r line; do
  if [[ $line == *=__GENERATE__ ]]; then
    echo "${line%%=*}=$(openssl rand -hex 32)"
  else
    echo "$line"
  fi
done < .env.example > "$tmp"
get() { grep -E "^$1=" "$tmp" | head -1 | cut -d= -f2-; }
sed -i \
  -e "s|^DATABASE_URL=__DERIVED__|DATABASE_URL=postgresql+asyncpg://app:$(get APP_DB_PASSWORD)@127.0.0.1:$(get PG_PORT)/harborline|" \
  -e "s|^VALKEY_URL=__DERIVED__|VALKEY_URL=redis://:$(get VALKEY_PASSWORD)@127.0.0.1:$(get VALKEY_PORT)/1|" \
  -e "s|^S3_ENDPOINT_URL=__DERIVED__|S3_ENDPOINT_URL=http://127.0.0.1:$(get S3_PORT)|" \
  "$tmp"
mv "$tmp" .env
echo "wrote .env with generated dev secrets"
