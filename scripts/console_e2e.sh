#!/usr/bin/env bash
# The browser run of the console (M7.B8). Called by make, which gives COMPOSE and UV:
#   console_e2e.sh run   a real browser against the demo that `make demo-ui` runs in another terminal
#   console_e2e.sh all   starts `make demo-ui` itself, runs the browser, waits for the four results
# One access token per person is issued here, on the demo database, and reaches the browser container
# by the name of its variable only. Nothing here prints a token; the browser test compares the logs of
# the services with the tokens and the session cookies and says only "found" or "not found".
set -euo pipefail
cd "$(dirname "$0")/.."

# Must be the version of @playwright/test in apps/console/e2e/package.json.
IMAGE=mcr.microsoft.com/playwright:v1.66.0-noble@sha256:34fd38488e4367bb217f88795119f8f07eb2822ee8684d7f24d3430945319bbe
E2E="$PWD/apps/console/e2e"
work=$(mktemp -d)
follower=
demo=

stop() {
  [ -z "$follower" ] || kill "$follower" 2>/dev/null || true
  # `all` only: the waiting of demo-ui, by the process group made for it below. The stack stays up.
  [ -z "$demo" ] || kill -TERM -- "-$demo" 2>/dev/null || true
  rm -rf "$work" # made above by mktemp: the logs that the browser test has read
}
trap stop EXIT

address() { # service, container port -> http://localhost:<port on this machine>
  local found
  found=$($COMPOSE port "$1" "$2")
  echo "http://localhost:${found##*:}"
}

token() { # account -> its token, for a variable only
  $UV run --frozen python scripts/demo_db.py run -- \
    python scripts/users.py issue-token --email "$1@harborline.example" --label console-e2e --days 1 | tail -n 1
}

browser() {
  local console mailpit
  console=$(address console 3000)
  mailpit=$(address mailpit 8025)
  mkdir -p docs/img
  $COMPOSE logs --no-color --follow api console worker >"$work/services.log" 2>&1 &
  follower=$!
  HARBORLINE_E2E_SAM=$(token demo-sam)
  HARBORLINE_E2E_FEI=$(token demo-fei)
  HARBORLINE_E2E_LEE=$(token demo-lee)
  export HARBORLINE_E2E_SAM HARBORLINE_E2E_FEI HARBORLINE_E2E_LEE
  # The host's network: the browser must open http://localhost, as a person does (Secure cookie and
  # origin check). Read-only except the pictures and /tmp.
  docker run --rm --init --name harborline-console-e2e --network host \
    --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
    --read-only --tmpfs /tmp --shm-size 1g -e HOME=/tmp -e CI=1 \
    -e HARBORLINE_E2E_SAM -e HARBORLINE_E2E_FEI -e HARBORLINE_E2E_LEE \
    -e E2E_CONSOLE_URL="$console" -e E2E_MAILPIT_URL="$mailpit" -e E2E_LOGS=/logs/services.log \
    -v "$E2E:/e2e:ro" -v "$PWD/docs/img:/img" -v "$work:/logs:ro" \
    -w /e2e "$IMAGE" node node_modules/@playwright/test/cli.js test
}

case "${1:-}" in
run)
  browser
  ;;
all)
  # Its own process group, so that `stop` ends exactly what was started here.
  setsid make demo-ui >"$work/demo-ui.log" 2>&1 &
  demo=$!
  echo "make demo-ui is starting (the first time this takes long)"
  until grep -q '^The console is ready' "$work/demo-ui.log"; do
    if ! kill -0 "$demo" 2>/dev/null; then
      tail -n 30 "$work/demo-ui.log"
      echo "make demo-ui ended before the console was ready" >&2
      exit 1
    fi
    sleep 2
  done
  browser
  code=0
  wait "$demo" || code=$?
  demo=
  sed -n '/^The console is ready/,$p' "$work/demo-ui.log"
  exit "$code"
  ;;
*)
  echo "usage: $0 run|all (use make console-e2e or make console-e2e-all)" >&2
  exit 2
  ;;
esac
