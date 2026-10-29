#!/usr/bin/env bash
# Preserve Compose interpolation, project image names and build arguments.
# Explicitly grant the build network entitlement required by recent Buildx.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

if [ "$#" -eq 0 ]; then
    set -- app rps
fi

docker compose build --print "$@" \
    | docker buildx bake --allow=network.host --load -f -
