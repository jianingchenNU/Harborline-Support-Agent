#!/usr/bin/env bash
# demo_gif.sh: walks through the damage claim in the running public demo (make demo-public, freshly
# started) and makes docs/img/damage-claim.gif from it. Free: the answers are recorded.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE=$(sed -n 's/^IMAGE=//p' scripts/console_e2e.sh)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
docker run --rm --init --name harborline-demo-gif --network host \
  --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
  --read-only --tmpfs /tmp --shm-size 1g -e HOME=/tmp -e E2E_CONSOLE_URL=http://localhost:8088 \
  -v "$PWD/apps/console/e2e:/e2e:ro" -v "$work:/out" -w /e2e "$IMAGE" node tour.mjs
uv run --frozen python scripts/demo_gif.py "$work" docs/img/damage-claim.gif
