#!/usr/bin/env bash
# start.sh <base> <release>: starts <base>/releases/<release> of the public demo on this machine, and
# the release before it again when it does not get healthy. Run on the server by deploy_public.sh.
#   <base>/secrets, <base>/state   stay from release to release
#   <base>/current                 the release that runs
set -euo pipefail
base=${1:?usage: start.sh <base> <release>} release=${2:?usage: start.sh <base> <release>}

if [[ -n ${ANTHROPIC_API_KEY:-} ]]; then
  echo "start: the public demo does not start while ANTHROPIC_API_KEY is set" >&2
  exit 1
fi
cd "$base"
bash "releases/$release/make-secrets.sh" "$base"
mkdir -p state

up() { # release
  local dir=$base/releases/$1
  ln -sfn ../../secrets "$dir/secrets"
  ln -sfn ../../state "$dir/state"
  PUBLIC_DIR=$dir docker compose --env-file "$dir/secrets/settings.env" --env-file "$dir/site.env" \
    -f "$dir/compose.prod.yml" up -d --remove-orphans --force-recreate --wait --wait-timeout 600
}

previous=$(readlink current || true)
previous=${previous#releases/}
if up "$release"; then
  ln -sfn "releases/$release" current
  echo "start: $release runs"
  exit 0
fi
echo "start: $release did not get healthy" >&2
if [[ -n $previous && $previous != "$release" ]]; then
  up "$previous" && echo "start: $previous runs again" >&2
fi
exit 1
