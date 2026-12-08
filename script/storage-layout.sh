#!/usr/bin/env bash
# Compares Ravenport's storage layout with test/snapshots/Ravenport.storageLayout.json, or rewrites the snapshot
# with --write. AST ids are dropped because they shift whenever any source in the build changes.
# A diff here means a slot moved: an upgrade over a live proxy would read old data under new names.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SNAPSHOT="$ROOT/test/snapshots/Ravenport.storageLayout.json"

layout() {
    (cd "$ROOT" && forge inspect Ravenport storageLayout --json) \
        | jq -S 'walk(if type == "object" then del(.astId) else . end)' \
        | sed -E 's/(t_struct\([A-Za-z0-9_]+\))[0-9]+_storage/\1_storage/g' \
        | jq -S .
}

if [ "${1:-}" = "--write" ]; then
    mkdir -p "$(dirname "$SNAPSHOT")"
    layout >"$SNAPSHOT"
    echo "wrote $SNAPSHOT"
else
    layout | diff -u "$SNAPSHOT" -
    echo "storage layout matches $SNAPSHOT"
fi
