#!/bin/sh
# Runs the end-to-end tests in their container with podman or docker (CONTAINER_ENGINE picks one), as CI does:
#   tests/e2e/container.sh [run.py args]
set -e
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
ENGINE=${CONTAINER_ENGINE:-$(command -v podman || command -v docker)}
$ENGINE build -q -t imtype-e2e -f "$ROOT/tests/e2e/Containerfile" "$ROOT/tests/e2e" > /dev/null
# Chromium's sandbox makes user namespaces, which docker's default seccomp profile refuses (podman's allows them)
OPTS=
case $(basename "$ENGINE") in docker) OPTS="--security-opt seccomp=unconfined" ;; esac
# Hyprland renders only through a DRM device (a GPU's, or vkms with Mesa's software rasterizer)
for dev in /dev/dri/renderD* /dev/dri/card*; do [ -e "$dev" ] && OPTS="$OPTS --device $dev"; done
exec $ENGINE run --rm $OPTS -e SHOW_LOGS -e KEEP_LOGS --shm-size=1g -v "$ROOT:/src:ro" imtype-e2e dbus-run-session -- \
    python3 /src/tests/e2e/run.py --imtype /src/target/release/imtype "$@"
