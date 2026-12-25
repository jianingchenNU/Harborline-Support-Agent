#!/usr/bin/env bash
# make-secrets.sh <PUBLIC_DIR>: the secrets of the public demo, made on the machine that runs it.
# Nothing is copied from the development machine, nothing is printed, and a file that exists stays.
set -euo pipefail
umask 077
if [[ $(id -u) == 0 ]]; then
  echo "make-secrets: run it as the user who runs the demo, not as root" >&2
  exit 1
fi
dir=${1:?usage: make-secrets.sh <PUBLIC_DIR>}/secrets
mkdir -p "$dir"
settings=$dir/settings.env key=$dir/approval_signing_key.pem jwks=$dir/approval_verify_keys.json

if [[ ! -e $settings ]]; then
  {
    for name in POSTGRES_PASSWORD APP_DB_PASSWORD APP_API_DB_PASSWORD APP_WORKER_DB_PASSWORD \
      MCP_DB_PASSWORD MCP_APP_DB_PASSWORD LOGISTICS_DB_PASSWORD VALKEY_PASSWORD S3_SECRET_KEY \
      EMAIL_WEBHOOK_SECRET MCP_SERVICE_TOKEN; do
      echo "$name=$(openssl rand -hex 32)"
    done
    echo "RUN_UID=$(id -u)"
    echo "RUN_GID=$(id -g)"
  } >"$settings.new"
  mv "$settings.new" "$settings"
fi

if [[ ! -e $key ]]; then
  openssl genpkey -algorithm ed25519 -out "$key.new" 2>/dev/null
  mv "$key.new" "$key"
  rm -f "$jwks"
fi
if [[ ! -e $jwks ]]; then  # as scripts/approval_keys.py: the public half, readable by commerce-mcp
  raw=$(openssl pkey -in "$key" -pubout -outform DER | tail -c 32 | od -An -v -tx1 | tr -d ' \n')
  bytes() { printf '%b' "$(sed 's/../\\x&/g' <<<"$raw")"; }
  x=$(bytes | openssl base64 -A | tr '+/' '-_' | tr -d '=')
  kid=hl-$(bytes | openssl dgst -sha256 -r | cut -c1-16)
  printf '{"keys": [{"kty": "OKP", "crv": "Ed25519", "x": "%s", "kid": "%s", "alg": "EdDSA", "use": "sig"}]}\n' \
    "$x" "$kid" >"$jwks"
fi
echo "make-secrets: ready in $dir (not shown)"
