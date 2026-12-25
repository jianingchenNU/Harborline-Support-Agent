#!/usr/bin/env bash
# deploy_public.sh <user@server> <domain> [commit]: the public demo on the server (docs/deploy.md).
# Runs on the owner's computer after release.yml has built the images of that commit (default: main).
# Copies files over SSH; no key, no secret and no data set leaves this machine.
set -euo pipefail
cd "$(dirname "$0")/.."
server=${1:?usage: deploy_public.sh <user@server> <domain> [commit]}
domain=${2:?usage: deploy_public.sh <user@server> <domain> [commit]}
commit=$(git rev-parse --verify "${3:-origin/main}^{commit}")
[[ $domain =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || { echo "deploy: not a domain: $domain" >&2; exit 2; }
base=${DEPLOY_DIR:-/opt/harborline}
registry=ghcr.io/jianingchennu
bundle=data/public/bundle
made_from=$(cat "$bundle/COMMIT" 2>/dev/null || echo nothing)
if [[ $made_from != "$commit" ]]; then
  echo "deploy: the bundle is made from $made_from, not from $commit." >&2
  echo "deploy: check out that commit without changes and run make demo-public-bundle" >&2
  exit 1
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
release=$(date -u +%Y%m%dT%H%M%SZ)-${commit:0:12}
{
  for pair in API:api WORKER:worker MCP:commerce-mcp LOGISTICS:logistics-mock CONSOLE:console; do
    image=$registry/harborline-${pair#*:}
    digest=$(docker buildx imagetools inspect "$image:$commit" --format '{{.Manifest.Digest}}')
    [[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "deploy: no image $image" >&2; exit 1; }
    echo "${pair%%:*}_IMAGE=$image@$digest"
  done
  echo "SITE_ADDRESS=$domain"
  echo "CONSOLE_ORIGIN=https://$domain"
  echo "HTTP_BIND=0.0.0.0:80"
  echo "HTTPS_BIND=0.0.0.0:443"
} >"$work/site.env"
# The files of that commit, not of the working folder
git archive "$commit" infra/compose.prod.yml infra/public | tar -x -C "$work"
mv "$work"/infra/compose.prod.yml "$work"/infra/public/* "$work/"
rm -r "$work/infra"
cp -r "$bundle" "$work/bundle"

# shellcheck disable=SC2029  # base and release are meant to be filled in here
ssh "$server" "mkdir -p '$base/releases/$release'"
rsync -a "$work/" "$server:$base/releases/$release/"
# shellcheck disable=SC2029
ssh "$server" "bash '$base/releases/$release/start.sh' '$base' '$release'"
for _ in $(seq 24); do # the first certificate takes a moment
  curl -fsS -m 5 "https://$domain/v1/auth/demo" 2>/dev/null | grep -q '"on":true' && {
    echo "deploy: https://$domain answers"
    exit 0
  }
  sleep 5
done
echo "deploy: the containers are healthy, but https://$domain does not answer (DNS? firewall?)" >&2
exit 1
