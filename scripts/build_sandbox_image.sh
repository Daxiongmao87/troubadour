#!/usr/bin/env bash
# build_sandbox_image.sh - build the Troubadour virtual-desktop image.
#
#   ./build_sandbox_image.sh
#   IMAGE=ghcr.io/me/troubadour-sandbox:v1 ./build_sandbox_image.sh
#
# Uses --network=host for RUN steps: this host's default docker bridge
# (docker0) does not exist, so the default build network cannot attach.

set -euo pipefail

IMAGE="${IMAGE:-troubadour-sandbox:latest}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

docker build --network=host -t "${IMAGE}" -f "${SCRIPT_DIR}/Dockerfile.sandbox" "${SCRIPT_DIR}"
