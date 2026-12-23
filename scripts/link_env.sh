#!/usr/bin/env bash
# `make link-env` in a second git worktree: .env becomes a link to the main worktree's .env, so
# both use the same passwords and ports and nobody opens or copies the file. dev_env.sh (make env,
# and with it make up and make demo) refuses to run through the link. Nothing is printed from it.
set -euo pipefail
cd "$(dirname "$0")/.."
common=$(git rev-parse --path-format=absolute --git-common-dir)
main=$(dirname "$common")
if [[ $(git rev-parse --path-format=absolute --git-dir) == "$common" ]]; then
  echo "link_env.sh: this is the main worktree; run make env here" >&2
  exit 1
fi
if [[ ! -f $main/.env ]]; then
  echo "link_env.sh: the main worktree has no .env; run make env there first" >&2
  exit 1
fi
if [[ -L .env && $(readlink -f .env) == "$(readlink -f "$main/.env")" ]]; then
  echo "link_env.sh: .env is already the link"
  exit 0
fi
if [[ -e .env || -L .env ]]; then
  echo "link_env.sh: this worktree has another .env; move it away first (nothing changed)" >&2
  exit 1
fi
ln -s "$main/.env" .env
echo "link_env.sh: .env links to the main worktree's"
