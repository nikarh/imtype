#!/bin/sh
# Records the README's animations into docs/media in the e2e container: tests/e2e/demo/record.sh [scene ...]
set -e
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
ENGINE=$(command -v podman || command -v docker)
$ENGINE build -q -t imtype-e2e "$ROOT/tests/e2e" > /dev/null
mkdir -p "$ROOT/docs/media"
exec $ENGINE run --rm --shm-size=1g -v "$ROOT:/src:ro" -v "$ROOT/docs/media:/out" --userns=keep-id imtype-e2e \
    dbus-run-session -- python3 /src/tests/e2e/demo/record.py --imtype /src/target/release/imtype --out /out "$@"
