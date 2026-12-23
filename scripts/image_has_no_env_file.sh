#!/usr/bin/env bash
# Fails if a file named .env* is anywhere in an image: scripts/image_has_no_env_file.sh <image>
# Runs only `find`, as root inside the container (to read every directory), without a network.
set -euo pipefail

image="${1:?usage: image_has_no_env_file.sh <image>}"
found="$(docker run --rm --network none --user 0 --entrypoint find "$image" / -xdev -name '.env*')"
if [ -n "$found" ]; then
  printf '%s holds .env files:\n%s\n' "$image" "$found" >&2
  exit 1
fi
echo "$image: no .env file"
